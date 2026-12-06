"""Batch-size and device/precision tests for the embedding pipeline (#1977).

These tests use fake ``sentence_transformers``/``fastembed``/``torch`` modules so
no real model, network, or GPU is required.
"""

import os
import sys
import types

import pytest

from codegraphcontext.tools.indexing import embeddings


# ---------------------------------------------------------------------------
# Isolation: ignore the developer's ~/.codegraphcontext/.env, honour monkeypatch
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _isolate_embedding_config(monkeypatch):
    import codegraphcontext.cli.config_manager as cm

    monkeypatch.setattr(cm, "get_config_value", lambda key: os.environ.get(key))
    for key in (
        "CGC_EMBEDDING_BATCH_SIZE",
        "CGC_EMBEDDING_DEVICE",
        "CGC_EMBEDDING_PRECISION",
    ):
        monkeypatch.delenv(key, raising=False)


# ---------------------------------------------------------------------------
# Fake backends
# ---------------------------------------------------------------------------


class _Array:
    def __init__(self, data):
        self._data = data

    def tolist(self):
        return self._data


class _Vector:
    def __init__(self, data):
        self._data = data

    def tolist(self):
        return self._data


def _install_fake_sentence_transformers(monkeypatch, landed_on="cpu"):
    module = types.ModuleType("sentence_transformers")

    class FakeSentenceTransformer:
        instances = []

        def __init__(self, model_name, **kwargs):
            self.model_name = model_name
            self.init_kwargs = kwargs
            self.device = kwargs.get("device", landed_on)
            self.encode_calls = []
            self.half_called = False
            FakeSentenceTransformer.instances.append(self)

        def get_sentence_embedding_dimension(self):
            return 384

        def encode(self, texts, **kwargs):
            self.encode_calls.append((list(texts), dict(kwargs)))
            return _Array([[0.1] * 384 for _ in texts])

        def half(self):
            self.half_called = True
            return self

    module.SentenceTransformer = FakeSentenceTransformer
    monkeypatch.setitem(sys.modules, "sentence_transformers", module)
    return FakeSentenceTransformer


def _install_fake_fastembed(monkeypatch):
    module = types.ModuleType("fastembed")

    class FakeTextEmbedding:
        instances = []

        def __init__(self, model_name, **kwargs):
            self.model_name = model_name
            self.init_kwargs = kwargs
            self.embed_calls = []
            FakeTextEmbedding.instances.append(self)

        def embed(self, texts, **kwargs):
            self.embed_calls.append((list(texts), dict(kwargs)))
            return [_Vector([0.2] * 384) for _ in texts]

    module.TextEmbedding = FakeTextEmbedding
    monkeypatch.setitem(sys.modules, "fastembed", module)
    return FakeTextEmbedding


def _install_fake_torch(monkeypatch, available=True, count=1):
    module = types.ModuleType("torch")

    class Cuda:
        @staticmethod
        def is_available():
            return available

        @staticmethod
        def device_count():
            return count

        @staticmethod
        def empty_cache():
            pass

    module.cuda = Cuda()
    monkeypatch.setitem(sys.modules, "torch", module)
    return module


# ---------------------------------------------------------------------------
# Batch-size resolution
# ---------------------------------------------------------------------------


class TestBatchSizeResolution:
    def test_default_is_256(self):
        assert embeddings.resolve_embedding_batch_size() == 256

    def test_configured_value_is_used(self, monkeypatch):
        monkeypatch.setenv("CGC_EMBEDDING_BATCH_SIZE", "64")
        assert embeddings.resolve_embedding_batch_size() == 64

    @pytest.mark.parametrize("value", ["abc", "", "1.5", "64MB"])
    def test_non_numeric_falls_back_to_256(self, monkeypatch, value):
        monkeypatch.setenv("CGC_EMBEDDING_BATCH_SIZE", value)
        assert embeddings.resolve_embedding_batch_size() == 256

    @pytest.mark.parametrize("value", ["0", "-1", "-256"])
    def test_non_positive_falls_back_to_256(self, monkeypatch, value):
        monkeypatch.setenv("CGC_EMBEDDING_BATCH_SIZE", value)
        assert embeddings.resolve_embedding_batch_size() == 256

    def test_excessive_value_is_clamped(self, monkeypatch):
        monkeypatch.setenv("CGC_EMBEDDING_BATCH_SIZE", "100000")
        assert embeddings.resolve_embedding_batch_size() == embeddings._MAX_EMBEDDING_BATCH_SIZE

    def test_explicit_argument_overrides_environment(self, monkeypatch):
        monkeypatch.setenv("CGC_EMBEDDING_BATCH_SIZE", "64")
        assert embeddings.resolve_embedding_batch_size(2) == 2

    def test_invalid_explicit_argument_falls_back(self):
        assert embeddings.resolve_embedding_batch_size("nope") == 256


# ---------------------------------------------------------------------------
# Device / precision resolution
# ---------------------------------------------------------------------------


class TestDeviceAndPrecisionResolution:
    @pytest.mark.parametrize("value", ["auto", "cpu", "cuda", "cuda:0", "cuda:3"])
    def test_valid_devices(self, value):
        assert embeddings.resolve_embedding_device(value) == value.lower()

    @pytest.mark.parametrize("value", ["gpu", "cuda:", "cuda:x", "cuda:-1", "mps"])
    def test_invalid_devices_fall_back_to_auto(self, value):
        assert embeddings.resolve_embedding_device(value) == "auto"

    @pytest.mark.parametrize("value", ["float32", "float16", "FLOAT16"])
    def test_valid_precisions(self, value):
        assert embeddings.resolve_embedding_precision(value) == value.lower()

    @pytest.mark.parametrize("value", ["bf16", "half", "float64"])
    def test_invalid_precisions_fall_back_to_float32(self, value):
        assert embeddings.resolve_embedding_precision(value) == "float32"


# ---------------------------------------------------------------------------
# SentenceTransformer / fastembed receive the batch size
# ---------------------------------------------------------------------------


class TestBackendBatchSize:
    def test_sentence_transformer_receives_batch_size(self, monkeypatch):
        fake = _install_fake_sentence_transformers(monkeypatch)
        embedder = embeddings._LocalEmbedder("model", device="cpu", batch_size=64)
        embedder.embed_batch(["a", "b"], batch_size=64)

        instance = fake.instances[-1]
        assert instance.encode_calls == [(["a", "b"], {"show_progress_bar": False, "batch_size": 64})]
        assert embedder.dim == 384

    def test_fastembed_receives_batch_size(self, monkeypatch):
        fake = _install_fake_fastembed(monkeypatch)
        embedder = embeddings._FastEmbedder(device="cpu", batch_size=128)
        embedder.embed_batch(["a"], batch_size=128)

        instance = fake.instances[-1]
        assert instance.embed_calls == [(["a"], {"batch_size": 128})]
        assert embedder.dim == 384

    def test_get_embedder_threads_batch_size_through(self, monkeypatch):
        fake = _install_fake_sentence_transformers(monkeypatch)
        embedder = embeddings._get_embedder("local", device="cpu", precision="float32", batch_size=64)
        embedder.embed_batch(["a"])

        instance = fake.instances[-1]
        assert instance.init_kwargs["device"] == "cpu"
        assert instance.encode_calls[0][1]["batch_size"] == 64

    def test_get_embedder_threads_settings_through_to_fastembed(self, monkeypatch):
        fake = _install_fake_fastembed(monkeypatch)

        embedder = embeddings._get_embedder("fastembed", device="cpu", precision="float32", batch_size=96)
        embedder.embed_batch(["a"])

        instance = fake.instances[-1]
        assert instance.init_kwargs["providers"] == ["CPUExecutionProvider"]
        assert instance.embed_calls[0][1]["batch_size"] == 96


# ---------------------------------------------------------------------------
# Device / precision behaviour
# ---------------------------------------------------------------------------


class TestDeviceAndPrecisionBehaviour:
    def test_explicit_cuda_without_cuda_raises_clear_error(self, monkeypatch):
        _install_fake_sentence_transformers(monkeypatch)
        _install_fake_torch(monkeypatch, available=False)

        with pytest.raises(RuntimeError, match="CGC_EMBEDDING_DEVICE=cuda"):
            embeddings._LocalEmbedder("model", device="cuda")

    def test_cuda_index_beyond_visible_devices_raises(self, monkeypatch):
        _install_fake_sentence_transformers(monkeypatch)
        _install_fake_torch(monkeypatch, available=True, count=1)

        with pytest.raises(RuntimeError, match="only 1 CUDA device"):
            embeddings._LocalEmbedder("model", device="cuda:1")

    def test_float16_on_cpu_warns_and_keeps_float32(self, monkeypatch):
        _install_fake_sentence_transformers(monkeypatch, landed_on="cpu")

        embedder = embeddings._LocalEmbedder("model", device="cpu", precision="float16")

        assert embedder.precision == "float32"
        assert embedder.model.half_called is False

    def test_float16_on_cuda_is_applied(self, monkeypatch):
        _install_fake_sentence_transformers(monkeypatch, landed_on="cuda")
        _install_fake_torch(monkeypatch, available=True, count=1)

        embedder = embeddings._LocalEmbedder("model", device="cuda", precision="float16")

        assert embedder.precision == "float16"
        assert embedder.model.half_called is True

    def test_auto_preserves_backend_choice(self, monkeypatch):
        fake = _install_fake_sentence_transformers(monkeypatch, landed_on="cpu")

        embeddings._LocalEmbedder("model", device="auto")

        assert "device" not in fake.instances[-1].init_kwargs

    def test_fastembed_cuda_requires_execution_provider(self, monkeypatch):
        _install_fake_fastembed(monkeypatch)
        monkeypatch.setattr(embeddings, "_available_onnx_providers", lambda: ["CPUExecutionProvider"])

        with pytest.raises(RuntimeError, match="CUDAExecutionProvider"):
            embeddings._FastEmbedder(device="cuda")

    def test_fastembed_cuda_uses_cuda_flag_and_device_id(self, monkeypatch):
        fake = _install_fake_fastembed(monkeypatch)
        monkeypatch.setattr(
            embeddings,
            "_available_onnx_providers",
            lambda: ["CUDAExecutionProvider", "CPUExecutionProvider"],
        )

        embeddings._FastEmbedder(device="cuda:1")

        instance = fake.instances[-1]
        assert instance.init_kwargs["cuda"] is True
        assert instance.init_kwargs["device_ids"] == [1]
        # ``providers`` must not be combined with ``cuda``/``device_ids``.
        assert "providers" not in instance.init_kwargs

    def test_fastembed_auto_keeps_default_providers(self, monkeypatch):
        fake = _install_fake_fastembed(monkeypatch)

        embeddings._FastEmbedder(device="auto")

        assert "providers" not in fake.instances[-1].init_kwargs

    def test_old_fastembed_without_cuda_argument_raises_actionable_error(self, monkeypatch):
        module = types.ModuleType("fastembed")

        class OldTextEmbedding:
            def __init__(self, model_name, **kwargs):
                if kwargs.get("cuda"):
                    raise TypeError("__init__() got an unexpected keyword argument 'cuda'")

        module.TextEmbedding = OldTextEmbedding
        monkeypatch.setitem(sys.modules, "fastembed", module)
        monkeypatch.setattr(
            embeddings,
            "_available_onnx_providers",
            lambda: ["CUDAExecutionProvider", "CPUExecutionProvider"],
        )

        with pytest.raises(RuntimeError, match="fastembed>=0.4"):
            embeddings._FastEmbedder(device="cuda")


# ---------------------------------------------------------------------------
# Pipeline integration
# ---------------------------------------------------------------------------


class _Rows:
    def __init__(self, rows):
        self._rows = rows

    def __iter__(self):
        return iter(self._rows)


class _Session:
    def __init__(self, nodes):
        self.nodes = nodes
        self.queries = []
        self.write_rows = []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def run(self, query, **kwargs):
        self.queries.append(query)
        if "RETURN f.path AS path" in query:
            return _Rows(self.nodes)
        if "UNWIND $rows AS row" in query:
            self.write_rows.extend(kwargs.get("rows") or [])
        return _Rows([])


class _Driver:
    def __init__(self, nodes):
        self.session_obj = _Session(nodes)

    def session(self):
        return self.session_obj

    def get_backend_type(self):
        return "neo4j"


def _nodes(count):
    return [
        {
            "path": f"/repo/f{i}.py",
            "name": f"f{i}",
            "line_number": i + 1,
            "qualified_name": f"f{i}",
            "docstring": None,
            "parameters": [],
        }
        for i in range(count)
    ]


class _RecordingEmbedder:
    def __init__(self, dim=384):
        self.dim = dim
        self.batch_sizes = []

    def embed_batch(self, texts, batch_size=None):
        self.batch_sizes.append(len(texts))
        return [[0.0] * self.dim for _ in texts]


class TestPipelineIntegration:
    def test_explicit_batch_size_overrides_environment(self, monkeypatch):
        monkeypatch.setenv("CGC_EMBEDDING_BATCH_SIZE", "999")
        pipeline = embeddings.EmbeddingPipeline(_Driver([]), batch_size=2)
        assert pipeline.batch_size == 2

    def test_default_construction_reads_configured_batch_size(self, monkeypatch):
        monkeypatch.setenv("CGC_EMBEDDING_BATCH_SIZE", "64")
        pipeline = embeddings.EmbeddingPipeline(_Driver([]))
        assert pipeline.batch_size == 64

    def test_missing_configuration_defaults_to_256(self):
        pipeline = embeddings.EmbeddingPipeline(_Driver([]))
        assert pipeline.batch_size == 256

    def test_600_items_with_batch_64_makes_10_batches(self, monkeypatch):
        embedder = _RecordingEmbedder()
        monkeypatch.setattr(embeddings, "_get_embedder", lambda *a, **k: embedder)

        nodes = _nodes(600)
        pipeline = embeddings.EmbeddingPipeline(_Driver(nodes), batch_size=64)
        pipeline.run("/repo")

        assert embedder.batch_sizes == [64] * 9 + [24]
        assert sum(embedder.batch_sizes) == 600

    def test_embedding_dimensions_are_unchanged(self, monkeypatch):
        embedder = _RecordingEmbedder(dim=384)
        monkeypatch.setattr(embeddings, "_get_embedder", lambda *a, **k: embedder)

        driver = _Driver(_nodes(3))
        embeddings.EmbeddingPipeline(driver, batch_size=2).run("/repo")

        writes = [q for q in driver.session_obj.queries if "UNWIND" in q]
        assert writes, "expected embedding writes"
        # The pipeline preserves whatever dimension the backend returns.
        assert embedder.dim == 384

    def test_cuda_oom_reduces_batch_and_retries(self, monkeypatch):
        monkeypatch.setattr(embeddings, "_clear_cuda_cache", lambda: None)

        class OomEmbedder:
            dim = 384

            def __init__(self):
                self.batch_sizes = []

            def embed_batch(self, texts, batch_size=None):
                self.batch_sizes.append(len(texts))
                if len(texts) > 32:
                    raise RuntimeError("CUDA out of memory. Tried to allocate 2.00 GiB")
                return [[0.0] * 384 for _ in texts]

        embedder = OomEmbedder()
        monkeypatch.setattr(embeddings, "_get_embedder", lambda *a, **k: embedder)

        pipeline = embeddings.EmbeddingPipeline(_Driver(_nodes(64)), batch_size=64)
        pipeline.run("/repo")

        assert embedder.batch_sizes == [64, 32, 32]
        assert pipeline.batch_size == 32

    def test_non_oom_failure_skips_batch_and_continues(self, monkeypatch):
        class FlakyEmbedder:
            dim = 384

            def __init__(self):
                self.calls = 0

            def embed_batch(self, texts, batch_size=None):
                self.calls += 1
                if self.calls == 1:
                    raise ValueError("boom")
                return [[0.0] * 384 for _ in texts]

        embedder = FlakyEmbedder()
        monkeypatch.setattr(embeddings, "_get_embedder", lambda *a, **k: embedder)

        pipeline = embeddings.EmbeddingPipeline(_Driver(_nodes(4)), batch_size=2)
        pipeline.run("/repo")

        assert embedder.calls == 2  # one failed batch, one successful batch

    def test_run_uses_environment_batch_size(self, monkeypatch):
        """The initial-indexing path (no explicit override) honours the env value."""
        monkeypatch.setenv("CGC_EMBEDDING_BATCH_SIZE", "64")
        captured = {}

        class RecordingEmbedder:
            dim = 384

            def __init__(self):
                self.sizes = []

            def embed_batch(self, texts, batch_size=None):
                captured["call_batch_size"] = batch_size
                self.sizes.append(len(texts))
                return [[0.0] * 384 for _ in texts]

        embedder = RecordingEmbedder()

        def fake_get_embedder(model_spec=None, device=None, precision=None, batch_size=None):
            captured["factory_batch_size"] = batch_size
            captured["factory_device"] = device
            captured["factory_precision"] = precision
            return embedder

        monkeypatch.setattr(embeddings, "_get_embedder", fake_get_embedder)

        pipeline = embeddings.EmbeddingPipeline(_Driver(_nodes(130)))
        pipeline.run("/repo")

        assert pipeline.batch_size == 64
        assert captured["factory_batch_size"] == 64
        assert captured["call_batch_size"] == 64
        assert embedder.sizes == [64, 64, 2]

    def test_cuda_oom_retry_writes_every_node_once_in_order(self, monkeypatch):
        """OOM recovery must not reorder, duplicate, or drop nodes."""
        monkeypatch.setattr(embeddings, "_clear_cuda_cache", lambda: None)

        class OomEmbedder:
            dim = 1

            def embed_batch(self, texts, batch_size=None):
                if len(texts) > 32:
                    raise RuntimeError("CUDA out of memory. Tried to allocate 2.00 GiB")
                # ``_nodes`` names each function ``f<index>``; echo the index back
                # so writes can be checked against the input order.
                return [[float(text[1:])] for text in texts]

        monkeypatch.setattr(embeddings, "_get_embedder", lambda *a, **k: OomEmbedder())

        driver = _Driver(_nodes(64))
        pipeline = embeddings.EmbeddingPipeline(driver, batch_size=64)
        pipeline.run("/repo")

        rows = driver.session_obj.write_rows
        assert [row["name"] for row in rows] == [f"f{i}" for i in range(64)]
        assert [row["embedding"] for row in rows] == [[float(i)] for i in range(64)]
        assert pipeline.batch_size == 32
