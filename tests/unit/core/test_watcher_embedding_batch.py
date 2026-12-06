"""The watcher's incremental embedding phase must honour CGC_EMBEDDING_BATCH_SIZE (#1977)."""

from unittest.mock import MagicMock, patch

from codegraphcontext.core.watcher import RepositoryEventHandler

_CONFIG = {
    "ENABLE_VECTOR_RESOLVE": "true",
    "ENABLE_INHERIT_RESOLVE": "false",
    "CGC_EMBEDDING_BATCH_SIZE": "32",
}


def _handler(tmp_path, monkeypatch):
    """Build a handler whose incremental update is reduced to the embedding phase."""
    builder = MagicMock()
    builder.get_repo_file_paths.return_value = []
    builder.get_caller_file_paths.return_value = []
    builder.get_inheritance_neighbor_paths.return_value = []
    builder.update_file_in_graph.return_value = {"path": str(tmp_path / "a.py")}
    builder.get_repo_class_lookup.return_value = {}
    builder.pre_scan_imports.return_value = {}

    handler = RepositoryEventHandler(builder, tmp_path, perform_initial_scan=False)
    monkeypatch.setattr(handler, "_should_ignore", lambda path: False)
    monkeypatch.setattr(handler, "_update_imports_map_for_file", lambda path: None)
    monkeypatch.setattr(handler, "_resolution_context", lambda path, data=None: [])
    handler._resolution_context_changed = False

    import codegraphcontext.cli.config_manager as config_manager

    monkeypatch.setattr(config_manager, "get_config_value", _CONFIG.get)

    import codegraphcontext.tools.indexing.embeddings as embeddings

    monkeypatch.setattr(embeddings, "probe_embedding_backend", lambda: (True, "fake"))
    return builder, handler


def test_watcher_constructs_pipeline_without_batch_override(tmp_path, monkeypatch):
    """The watcher must let EmbeddingPipeline read the configured size itself."""
    builder, handler = _handler(tmp_path, monkeypatch)

    with patch("codegraphcontext.tools.indexing.embeddings.EmbeddingPipeline") as pipeline_cls:
        handler._handle_modification_locked(str(tmp_path / "a.py"))

    pipeline_cls.assert_called_once_with(builder.driver)
    assert "batch_size" not in pipeline_cls.call_args.kwargs
    pipeline_cls.return_value.invalidate_for_file.assert_called_once()
    pipeline_cls.return_value.run.assert_called_once()


def test_watcher_pipeline_reads_configured_batch_size(tmp_path, monkeypatch):
    """The configured value must reach the embedding backend from the watcher path."""
    builder, handler = _handler(tmp_path, monkeypatch)
    session = builder.driver.session.return_value.__enter__.return_value
    row = {
        "path": "/repo/a.py",
        "name": "f",
        "line_number": 1,
        "qualified_name": "f",
        "docstring": None,
        "parameters": [],
    }

    class _Result(list):
        def single(self):
            return {"cleared": 0}

    def _run(query, **kwargs):
        return _Result([row]) if "RETURN f.path AS path" in query else _Result()

    session.run.side_effect = _run

    recorded = {}

    class StubEmbedder:
        dim = 384

        def embed_batch(self, texts, batch_size=None):
            recorded["call_batch_size"] = batch_size
            return [[0.0] * 384 for _ in texts]

    import codegraphcontext.tools.indexing.embeddings as embeddings

    def fake_get_embedder(model_spec=None, device=None, precision=None, batch_size=None):
        recorded["factory_batch_size"] = batch_size
        return StubEmbedder()

    monkeypatch.setattr(embeddings, "_get_embedder", fake_get_embedder)

    handler._handle_modification_locked(str(tmp_path / "a.py"))

    assert recorded["factory_batch_size"] == 32
    assert recorded["call_batch_size"] == 32
