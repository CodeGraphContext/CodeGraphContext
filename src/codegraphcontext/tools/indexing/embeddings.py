# src/codegraphcontext/tools/indexing/embeddings.py
"""Batch embedding generation for Function nodes across graph backends.

Usage (after indexing is complete):
    from codegraphcontext.tools.indexing.embeddings import EmbeddingPipeline
    pipeline = EmbeddingPipeline(driver)
    pipeline.run(repo_path="/opt/repos/myapp")

Embeddings are stored on each Function node as ``embedding`` (list[float]).
Neo4j additionally creates a vector index named ``function_embeddings``.
Embedded backends (KùzuDB, LadybugDB) and FalkorDB store embeddings as node
properties; similarity search uses in-process cosine scoring (see
``vector_resolver``).

Model selection (via env var CGC_EMBEDDING_MODEL):
  - "openai"         → text-embedding-3-small via OpenAI API  (requires OPENAI_API_KEY)
  - "local"          → sentence-transformers/all-MiniLM-L6-v2 if installed, else fastembed
  - "fastembed"      → fastembed BAAI/bge-small-en-v1.5 (ONNX, no torch required)
  - "litellm/<model>" → any LiteLLM embedding model, e.g.
                        litellm/bedrock/amazon.titan-embed-text-v2:0
                        (requires the ``litellm`` extra)
  - any HF model ID  → loaded via sentence-transformers

Batching and device selection (all optional, CPU defaults):
  - CGC_EMBEDDING_BATCH_SIZE  number of texts per embedding call (default 256,
                              clamped to 8192; invalid values fall back to 256).
  - CGC_EMBEDDING_DEVICE      "auto" (default), "cpu", "cuda", or "cuda:N".
  - CGC_EMBEDDING_PRECISION   "float32" (default) or "float16" (CUDA only).

Explicit CUDA requests raise a clear error when the requested runtime is not
available. ``auto`` leaves tie-breaking to the backend, which is the historical
behaviour, so CPU-only installs keep working unchanged.
"""

from __future__ import annotations

import math
import os
import time
from typing import Any, Dict, List, Optional, Tuple

from ...utils.debug_log import info_logger, warning_logger, error_logger

_DIM_OPENAI = 1536
_DIM_MINILM = 384
_DIM_BGE_SMALL = 384

_VECTOR_INDEX_NAME = "function_embeddings"

_LITELLM_PREFIX = "litellm/"

_EMBEDDING_MODEL_DEFAULT = "sentence-transformers/all-MiniLM-L6-v2"
_FASTEMBED_MODEL_DEFAULT = "BAAI/bge-small-en-v1.5"

_DEFAULT_EMBEDDING_BATCH_SIZE = 256
# A single encode/embed call beyond this is almost certainly a configuration
# mistake and risks exhausting RAM/VRAM, so the runtime clamps it.
_MAX_EMBEDDING_BATCH_SIZE = 8192
_DEFAULT_EMBEDDING_DEVICE = "auto"
_DEFAULT_EMBEDDING_PRECISION = "float32"
_SUPPORTED_EMBEDDING_PRECISIONS = ("float32", "float16")


def _config_value(key: str, default: str) -> str:
    """Read a CGC config value using the normal env > .env > default order."""
    try:
        from ...cli.config_manager import get_config_value

        value = get_config_value(key)
    except Exception:
        value = os.environ.get(key)
    if value is None:
        return default
    value = str(value).strip()
    return value or default


def resolve_embedding_batch_size(value: Any = None) -> int:
    """Return a safe embedding batch size from *value* or CGC config.

    Explicit constructor arguments win. Missing, non-numeric, or non-positive
    values fall back to 256; oversized values are clamped to 8192.
    """
    if value is None:
        value = _config_value("CGC_EMBEDDING_BATCH_SIZE", str(_DEFAULT_EMBEDDING_BATCH_SIZE))
    try:
        size = int(str(value).strip())
    except (TypeError, ValueError):
        warning_logger(f"[EMBED] Invalid CGC_EMBEDDING_BATCH_SIZE={value!r}; using {_DEFAULT_EMBEDDING_BATCH_SIZE}.")
        return _DEFAULT_EMBEDDING_BATCH_SIZE
    if size <= 0:
        warning_logger(f"[EMBED] CGC_EMBEDDING_BATCH_SIZE must be positive; using {_DEFAULT_EMBEDDING_BATCH_SIZE}.")
        return _DEFAULT_EMBEDDING_BATCH_SIZE
    if size > _MAX_EMBEDDING_BATCH_SIZE:
        warning_logger(
            f"[EMBED] CGC_EMBEDDING_BATCH_SIZE={size} exceeds the supported maximum; using {_MAX_EMBEDDING_BATCH_SIZE}."
        )
        return _MAX_EMBEDDING_BATCH_SIZE
    return size


def resolve_embedding_device(value: Any = None) -> str:
    """Return ``auto``, ``cpu``, ``cuda``, or ``cuda:N`` from *value* or CGC config."""
    if value is None:
        value = _config_value("CGC_EMBEDDING_DEVICE", _DEFAULT_EMBEDDING_DEVICE)
    device = str(value).strip().lower()
    if device in ("auto", "cpu", "cuda"):
        return device
    if device.startswith("cuda:") and device[len("cuda:") :].isdigit():
        return device
    if device:
        warning_logger(
            f"[EMBED] Invalid CGC_EMBEDDING_DEVICE={value!r}; expected auto, cpu, cuda, or cuda:N. Using 'auto'."
        )
    return _DEFAULT_EMBEDDING_DEVICE


def resolve_embedding_precision(value: Any = None) -> str:
    """Return ``float32`` or ``float16`` from *value* or CGC config."""
    if value is None:
        value = _config_value("CGC_EMBEDDING_PRECISION", _DEFAULT_EMBEDDING_PRECISION)
    precision = str(value).strip().lower()
    if precision in _SUPPORTED_EMBEDDING_PRECISIONS:
        return precision
    if precision:
        warning_logger(
            f"[EMBED] Invalid CGC_EMBEDDING_PRECISION={value!r}; expected float32 or float16. Using float32."
        )
    return _DEFAULT_EMBEDDING_PRECISION


def _validate_torch_device(device: str) -> None:
    """Raise a clear error when an explicit CUDA device cannot be honoured."""
    if not device.startswith("cuda"):
        return
    try:
        import torch
    except Exception as exc:
        raise RuntimeError(
            f"CGC_EMBEDDING_DEVICE={device} requires PyTorch with CUDA support, "
            "but torch is not importable. Install a CUDA-enabled PyTorch build or "
            "set CGC_EMBEDDING_DEVICE=auto/cpu."
        ) from exc
    if not torch.cuda.is_available():
        raise RuntimeError(
            f"CGC_EMBEDDING_DEVICE={device} was requested but CUDA is not available. "
            "Install a CUDA-enabled PyTorch build and verify torch.cuda.is_available(), "
            "or set CGC_EMBEDDING_DEVICE=auto/cpu."
        )
    if ":" in device:
        index = int(device.split(":", 1)[1])
        count = torch.cuda.device_count()
        if index >= count:
            raise RuntimeError(
                f"CGC_EMBEDDING_DEVICE={device} was requested but only {count} CUDA device(s) are visible."
            )


def _available_onnx_providers() -> List[str]:
    try:
        import onnxruntime as ort

        return list(ort.get_available_providers())
    except Exception:
        return []


def _apply_sentence_transformer_precision(model: Any, precision: str, device: str) -> str:
    """Enable FP16 only when the model is actually on a CUDA device."""
    if precision != "float16":
        return "float32"
    actual_device = str(getattr(model, "device", device))
    if not actual_device.startswith("cuda"):
        warning_logger(f"[EMBED] CGC_EMBEDDING_PRECISION=float16 requires CUDA; using float32 on {actual_device}.")
        return "float32"
    try:
        model.half()
    except Exception as exc:
        warning_logger(f"[EMBED] Could not enable float16 ({exc}); using float32.")
        return "float32"
    info_logger("[EMBED] SentenceTransformer running in float16 on CUDA")
    return "float16"


def _is_cuda_out_of_memory(exc: BaseException) -> bool:
    message = str(exc).lower()
    return "out of memory" in message and ("cuda" in message or "gpu" in message)


def _clear_cuda_cache() -> None:
    try:
        import torch

        if torch.cuda.is_available():
            torch.cuda.empty_cache()
    except Exception:
        pass


def detect_graph_backend(driver: Any) -> str:
    """Return a stable backend id for the active graph driver wrapper."""
    if hasattr(driver, "get_backend_type"):
        return driver.get_backend_type()
    cls = type(driver).__name__
    if cls == "Neo4jDriverWrapper":
        return "neo4j"
    if cls in ("FalkorDBDriverWrapper", "FalkorDBRemoteDriverWrapper"):
        return "falkordb"
    if cls in ("KuzuDriverWrapper", "LadybugDriverWrapper", "EmbeddedDriverWrapper"):
        backend_id = getattr(driver, "_backend_id", None)
        if backend_id:
            return backend_id
        return "kuzudb"
    return "unknown"


def cosine_similarity(a: List[float], b: List[float]) -> float:
    """Cosine similarity between two equal-length vectors."""
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    norm_a = math.sqrt(sum(x * x for x in a))
    norm_b = math.sqrt(sum(y * y for y in b))
    if norm_a == 0.0 or norm_b == 0.0:
        return 0.0
    return dot / (norm_a * norm_b)


def _build_text(fn: Dict[str, Any]) -> str:
    """Construct the text to embed for a Function node."""
    parts: List[str] = []
    qname = fn.get("qualified_name") or fn.get("name") or ""
    if qname:
        parts.append(qname)
    if fn.get("docstring"):
        parts.append(fn["docstring"])
    params = fn.get("parameters") or fn.get("args") or []
    if params:
        parts.append("params: " + ", ".join(str(p) for p in params))
    return " | ".join(parts) or "(anonymous)"


class _OpenAIEmbedder:
    def __init__(self, model: str = "text-embedding-3-small"):
        try:
            import openai
        except ImportError:
            raise ImportError("openai package required: pip install openai")
        self.client = openai.OpenAI(api_key=os.environ["OPENAI_API_KEY"])
        self.model = model
        self.dim = _DIM_OPENAI

    def embed_batch(self, texts: List[str], batch_size: Optional[int] = None) -> List[List[float]]:
        # The caller already split ``texts`` into one API request; the knob has
        # no separate meaning for the hosted endpoint.
        response = self.client.embeddings.create(input=texts, model=self.model)
        return [item.embedding for item in response.data]


class _LocalEmbedder:
    def __init__(
        self,
        model_name: str = _EMBEDDING_MODEL_DEFAULT,
        device: str = _DEFAULT_EMBEDDING_DEVICE,
        precision: str = _DEFAULT_EMBEDDING_PRECISION,
        batch_size: Optional[int] = None,
    ):
        try:
            from sentence_transformers import SentenceTransformer
        except ImportError:
            raise ImportError("sentence-transformers package required: pip install sentence-transformers")
        self.device = resolve_embedding_device(device)
        self.batch_size = batch_size
        _validate_torch_device(self.device)
        model_kwargs: Dict[str, Any] = {}
        if self.device != "auto":
            model_kwargs["device"] = self.device
        self.model = SentenceTransformer(model_name, **model_kwargs)
        self.precision = _apply_sentence_transformer_precision(self.model, precision, self.device)
        self.dim = self.model.get_sentence_embedding_dimension()

    def embed_batch(self, texts: List[str], batch_size: Optional[int] = None) -> List[List[float]]:
        kwargs: Dict[str, Any] = {"show_progress_bar": False}
        size = batch_size or self.batch_size
        if size:
            kwargs["batch_size"] = size
        return self.model.encode(texts, **kwargs).tolist()


class _FastEmbedder:
    """ONNX-based embedder via fastembed — no torch required, works on Python 3.13."""

    def __init__(
        self,
        model_name: str = _FASTEMBED_MODEL_DEFAULT,
        device: str = _DEFAULT_EMBEDDING_DEVICE,
        precision: str = _DEFAULT_EMBEDDING_PRECISION,
        batch_size: Optional[int] = None,
    ):
        try:
            from fastembed import TextEmbedding
        except ImportError:
            raise ImportError("fastembed package required: pip install fastembed")
        self.device = resolve_embedding_device(device)
        self.precision = precision
        self.batch_size = batch_size
        if precision == "float16":
            warning_logger("[EMBED] fastembed does not expose a float16 switch; using the model's packed precision.")
        model_kwargs: Dict[str, Any] = {"model_name": model_name}
        if self.device == "cpu":
            model_kwargs["providers"] = ["CPUExecutionProvider"]
        elif self.device.startswith("cuda"):
            if "CUDAExecutionProvider" not in _available_onnx_providers():
                raise RuntimeError(
                    f"CGC_EMBEDDING_DEVICE={self.device} was requested for the fastembed "
                    "backend, but onnxruntime has no CUDAExecutionProvider. Install the "
                    "GPU-enabled package (pip install fastembed-gpu) with a matching "
                    "onnxruntime-gpu/CUDA runtime, or set CGC_EMBEDDING_DEVICE=auto/cpu."
                )
            # ``providers`` is mutually exclusive with ``cuda``/``device_ids``
            # in fastembed, so request CUDA through its dedicated argument.
            model_kwargs["cuda"] = True
            if ":" in self.device:
                model_kwargs["device_ids"] = [int(self.device.split(":", 1)[1])]
                model_kwargs["lazy_load"] = True
        try:
            self._model = TextEmbedding(**model_kwargs)
        except TypeError as exc:
            if "cuda" in model_kwargs and "cuda" in str(exc):
                raise RuntimeError(
                    "This fastembed build does not accept the 'cuda' argument "
                    "(fastembed>=0.4 is required for GPU selection). Upgrade with "
                    "'pip install -U fastembed-gpu' or set CGC_EMBEDDING_DEVICE=auto/cpu."
                ) from exc
            raise
        self.dim = _DIM_BGE_SMALL

    def embed_batch(self, texts: List[str], batch_size: Optional[int] = None) -> List[List[float]]:
        kwargs: Dict[str, Any] = {}
        size = batch_size or self.batch_size
        if size:
            kwargs["batch_size"] = size
        return [vec.tolist() for vec in self._model.embed(texts, **kwargs)]


def _item_field(item: Any, key: str) -> Any:
    """Read ``key`` from a LiteLLM embedding item, which may be a dict or an object."""
    return item[key] if isinstance(item, dict) else getattr(item, key)


class _LiteLLMEmbedder:
    """Embeddings through the LiteLLM SDK (Bedrock, Cohere, Voyage, Gemini, Azure, Ollama, ...).

    Credentials come from the provider's own environment variables;
    LITELLM_API_BASE sets the endpoint for routes that need one, such as a self
    hosted ollama/ or hosted_vllm/ server.
    """

    def __init__(self, model: str):
        if not model:
            raise ValueError("CGC_EMBEDDING_MODEL=litellm/ needs a model, e.g. litellm/cohere/embed-english-v3.0")
        # Stop LiteLLM from loading a .env file from the working directory on import.
        os.environ.setdefault("LITELLM_MODE", "PRODUCTION")
        try:
            import litellm
        except ImportError as e:
            raise ImportError("litellm package required: pip install 'codegraphcontext[litellm]'") from e
        # Looking up an unmapped model otherwise prints a provider banner to stdout.
        litellm.suppress_debug_info = True
        self._litellm = litellm
        self.model = model
        self._kwargs: Dict[str, Any] = {}
        api_base = os.environ.get("LITELLM_API_BASE")
        if api_base:
            self._kwargs["api_base"] = api_base.rstrip("/")
        self._dim: Optional[int] = None

    @property
    def dim(self) -> int:
        # Only the indexing pipeline reads this (to size the Neo4j vector
        # index), so it's resolved on first use: LiteLLM's model map knows it
        # for most hosted models; anything else (a self hosted model) is
        # measured with one probe call.
        if self._dim is None:
            try:
                size = self._litellm.get_model_info(self.model).get("output_vector_size")
            except Exception:
                size = None
            if not (isinstance(size, int) and size > 0):
                size = len(self.embed_batch(["dimension probe"])[0])
            self._dim = size
        return self._dim

    def embed_batch(self, texts: List[str], batch_size: Optional[int] = None) -> List[List[float]]:
        # The caller already split ``texts`` into one provider request.
        response = self._litellm.embedding(model=self.model, input=texts, drop_params=True, **self._kwargs)
        items = sorted(response.data, key=lambda item: _item_field(item, "index"))
        if len(items) != len(texts):
            raise RuntimeError(f"LiteLLM ({self.model}) returned {len(items)} embeddings for {len(texts)} inputs")
        return [list(_item_field(item, "embedding")) for item in items]


def probe_embedding_backend(model_spec: Optional[str] = None):
    """Cheaply check whether ENABLE_VECTOR_RESOLVE can actually run.

    Import-level only — nothing heavy is loaded. Returns (ok, detail) where
    *detail* names what is missing, so callers can surface a message that
    distinguishes "vector resolve is working" from "vector resolve has never
    run" (#1597).
    """
    import importlib.util as _ilu

    spec = model_spec or os.environ.get("CGC_EMBEDDING_MODEL", "local")
    if spec.startswith(_LITELLM_PREFIX):
        if not spec[len(_LITELLM_PREFIX) :]:
            return False, "CGC_EMBEDDING_MODEL=litellm/ names no model (use litellm/<provider>/<model>)"
        if _ilu.find_spec("litellm") is None:
            return False, (
                f"CGC_EMBEDDING_MODEL={spec} but the 'litellm' package is not installed "
                "(pip install 'codegraphcontext[litellm]')"
            )
        return True, "litellm"
    if spec == "openai":
        if _ilu.find_spec("openai") is None:
            return False, "CGC_EMBEDDING_MODEL=openai but the 'openai' package is not installed"
        if not os.environ.get("OPENAI_API_KEY"):
            return False, "CGC_EMBEDDING_MODEL=openai but OPENAI_API_KEY is not set"
        return True, "openai"
    if spec == "fastembed":
        if _ilu.find_spec("fastembed") is None:
            return False, "CGC_EMBEDDING_MODEL=fastembed but the 'fastembed' package is not installed"
        return True, "fastembed"
    # 'local' (default) or an explicit sentence-transformers model name
    if _ilu.find_spec("sentence_transformers") is not None:
        return True, "sentence-transformers"
    if spec == "local" and _ilu.find_spec("fastembed") is not None:
        return True, "fastembed"
    return False, (
        "no embedding backend installed — ENABLE_VECTOR_RESOLVE needs "
        "'sentence-transformers' or 'fastembed' (pip install fastembed)"
    )


def _get_embedder(
    model_spec: Optional[str] = None,
    device: Optional[str] = None,
    precision: Optional[str] = None,
    batch_size: Optional[int] = None,
):
    """Return the appropriate embedder based on CGC_EMBEDDING_MODEL env var."""
    spec = model_spec or os.environ.get("CGC_EMBEDDING_MODEL", "local")
    device = resolve_embedding_device(device)
    precision = resolve_embedding_precision(precision)
    batch_size = resolve_embedding_batch_size(batch_size)
    if spec.startswith(_LITELLM_PREFIX):
        return _LiteLLMEmbedder(spec[len(_LITELLM_PREFIX) :])
    if spec == "openai":
        return _OpenAIEmbedder()
    if spec == "fastembed":
        return _FastEmbedder(device=device, precision=precision, batch_size=batch_size)
    if spec == "local":
        try:
            return _LocalEmbedder(
                _EMBEDDING_MODEL_DEFAULT,
                device=device,
                precision=precision,
                batch_size=batch_size,
            )
        except ImportError:
            info_logger("sentence-transformers not available; falling back to fastembed (ONNX)")
            return _FastEmbedder(device=device, precision=precision, batch_size=batch_size)
    return _LocalEmbedder(spec, device=device, precision=precision, batch_size=batch_size)


class EmbeddingPipeline:
    """Reads Function nodes, generates embeddings, and writes them back."""

    def __init__(self, driver: Any, batch_size: Optional[int] = None):
        self.driver = driver
        # An explicit argument wins; otherwise read CGC_EMBEDDING_BATCH_SIZE.
        self.batch_size = resolve_embedding_batch_size(batch_size)
        self.device = resolve_embedding_device()
        self.precision = resolve_embedding_precision()
        self._backend = detect_graph_backend(driver)

    def _ensure_vector_index(self, dim: int) -> None:
        """Create a native vector index when the backend supports one."""
        if self._backend != "neo4j":
            info_logger(
                f"[EMBED] Backend '{self._backend}' uses property storage "
                "(cosine search in-process during vector resolve)"
            )
            return
        with self.driver.session() as session:
            try:
                session.run(
                    f"""
                    CREATE VECTOR INDEX {_VECTOR_INDEX_NAME} IF NOT EXISTS
                    FOR (f:Function) ON (f.embedding)
                    OPTIONS {{indexConfig: {{
                        `vector.dimensions`: {dim},
                        `vector.similarity_function`: 'cosine'
                    }}}}
                    """
                )
                info_logger(f"[EMBED] Vector index '{_VECTOR_INDEX_NAME}' ready (dim={dim})")
            except Exception as e:
                warning_logger(f"[EMBED] Could not create vector index: {e}")

    def _unembedded_predicate(self) -> str:
        if self._backend in ("kuzudb", "ladybugdb"):
            return "(f.embedding IS NULL OR size(f.embedding) = 0)"
        return "f.embedding IS NULL"

    def _fetch_unembedded(self, repo_path: str) -> List[Tuple[str, str, Dict[str, Any]]]:
        """Return (path, name, props) for Function nodes without an embedding."""
        repo_path_prefix = repo_path.rstrip("/") + "/"
        predicate = self._unembedded_predicate()
        with self.driver.session() as session:
            result = session.run(
                f"""
                MATCH (f:Function)
                WHERE f.path STARTS WITH $repo_path_prefix
                  AND {predicate}
                RETURN f.path AS path, f.name AS name, f.line_number AS line_number,
                       f.qualified_name AS qualified_name,
                       f.docstring AS docstring,
                       f.parameters AS parameters
                """,
                repo_path_prefix=repo_path_prefix,
            )
            return [
                (
                    row["path"],
                    row["name"],
                    {
                        "line_number": row["line_number"],
                        "qualified_name": row.get("qualified_name"),
                        "docstring": row.get("docstring"),
                        "parameters": row.get("parameters") or [],
                    },
                )
                for row in result
            ]

    def _write_embeddings(self, rows: List[Dict[str, Any]]) -> None:
        with self.driver.session() as session:
            session.run(
                """
                UNWIND $rows AS row
                MATCH (f:Function {name: row.name, path: row.path})
                WHERE row.line_number IS NULL OR f.line_number = row.line_number
                SET f.embedding = row.embedding
                """,
                rows=rows,
            )

    def invalidate_for_file(self, file_path: str) -> int:
        """Clear embeddings for all Function nodes in the given file."""
        with self.driver.session() as session:
            result = session.run(
                """
                MATCH (f:Function {path: $path})
                WHERE f.embedding IS NOT NULL
                REMOVE f.embedding
                RETURN count(f) AS cleared
                """,
                path=file_path,
            )
            row = result.single()
            cleared = row["cleared"] if row else 0
            info_logger(f"[EMBED] Invalidated {cleared} embeddings for {file_path}")
            return cleared

    def run(self, repo_path: str, model_spec: Optional[str] = None) -> None:
        """Generate and persist embeddings for all un-embedded Function nodes in repo."""
        embedder = _get_embedder(
            model_spec,
            device=self.device,
            precision=self.precision,
            batch_size=self.batch_size,
        )
        self._ensure_vector_index(embedder.dim)

        info_logger(f"[EMBED] Fetching un-embedded functions for {repo_path} ...")
        nodes = self._fetch_unembedded(repo_path)
        info_logger(f"[EMBED] Found {len(nodes)} functions to embed")

        if not nodes:
            return

        total = 0
        batch_num = 0
        t0 = time.time()
        index = 0
        n_batches = (len(nodes) + self.batch_size - 1) // self.batch_size
        while index < len(nodes):
            batch = nodes[index : index + self.batch_size]
            texts = [_build_text({"name": name, **props}) for _path, name, props in batch]
            try:
                vectors = embedder.embed_batch(texts, batch_size=self.batch_size)
            except Exception as e:
                # A CUDA OOM is recoverable: halve the batch and retry the same
                # slice instead of dropping the functions it covers.
                if _is_cuda_out_of_memory(e) and self.batch_size > 1:
                    reduced = max(1, self.batch_size // 2)
                    warning_logger(
                        f"[EMBED] CUDA out of memory at batch_size={self.batch_size}; "
                        f"reducing to {reduced} and retrying"
                    )
                    self.batch_size = reduced
                    _clear_cuda_cache()
                    n_batches = batch_num + (len(nodes) - index + self.batch_size - 1) // self.batch_size
                    continue
                error_logger(f"[EMBED] Batch {batch_num + 1}/{n_batches} failed: {e}")
                index += len(batch)
                batch_num += 1
                continue

            if len(vectors) != len(batch):
                warning_logger(
                    f"[EMBED] Batch {batch_num + 1}/{n_batches} length mismatch: "
                    f"got {len(vectors)} vectors for {len(batch)} inputs; skipping batch"
                )
                index += len(batch)
                batch_num += 1
                continue

            write_rows = [
                {
                    "path": path,
                    "name": name,
                    "line_number": props.get("line_number"),
                    "embedding": vec,
                }
                for (path, name, props), vec in zip(batch, vectors)
            ]
            self._write_embeddings(write_rows)
            total += len(write_rows)
            index += len(batch)
            batch_num += 1

            if batch_num % 10 == 0 or batch_num == n_batches:
                elapsed = time.time() - t0
                pct = int(100 * total / len(nodes))
                info_logger(f"[EMBED] batch {batch_num}/{n_batches} — {total}/{len(nodes)} ({pct}%) in {elapsed:.1f}s")

        info_logger(f"[EMBED] Done: {total} embeddings written in {time.time() - t0:.1f}s")
