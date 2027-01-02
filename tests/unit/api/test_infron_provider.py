from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from codegraphcontext.viz import server


@pytest.fixture
def infron_post(monkeypatch):
    for key in (
        "LITELLM_MODEL", "GEMINI_API_KEY", "OPENAI_API_KEY", "ATLASCLOUD_API_KEY", "ATLAS_CLOUD_API_KEY",
        "CHEAPER_INFERENCE_API_KEY", "API_ROUTE_API_KEY", "STANDARDCOMPUTE_API_KEY", "RUNCRATE_API_KEY",
        "WORLDROUTER_API_KEY", "REQUESTY_API_KEY", "REQUESTY_API_BASE", "REQUESTY_MODEL",
        "INFRON_API_BASE", "INFRON_MODEL",
    ):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("INFRON_API_KEY", "infron-test-key")
    post = MagicMock()
    post.return_value.status_code = 200
    post.return_value.json.return_value = {"choices": [{"message": {"content": "MATCH (n) RETURN n"}}]}
    monkeypatch.setattr(server.requests, "post", post)
    return post


def test_infron_graph_query_translates_and_explains(infron_post, monkeypatch):
    infron_post.return_value.json.side_effect = [
        {"choices": [{"message": {"content": '{"cypher_query":"MATCH (n) RETURN n LIMIT 1"}'}}]},
        {"choices": [{"message": {"content": "Found Widget."}}]},
    ]
    node = {"_label": "Class", "name": "Widget", "path": "/project/widget.py"}
    record = MagicMock()
    record.items.return_value = [("n", node)]
    record.values.return_value = [node]
    database = MagicMock()
    session = database.get_driver.return_value.session.return_value.__enter__.return_value
    session.run.return_value = [record]
    monkeypatch.setattr(server, "db_manager", database)

    response = TestClient(server.app).post("/api/ai_query", json={"query": "Find a class"})

    assert response.status_code == 200
    assert response.json()["nodes"][0]["name"] == "Widget"
    assert response.json()["explanation"] == "Found Widget."
    session.run.assert_called_once_with("MATCH (n) RETURN n LIMIT 1")
    assert infron_post.call_count == 2
    for request in infron_post.call_args_list:
        assert request.args[0] == "https://llm.onerouter.pro/v1/chat/completions"
        assert request.kwargs["headers"]["Authorization"] == "Bearer infron-test-key"
        assert request.kwargs["json"]["model"] == "openai/gpt-4o-mini"
        assert [msg["role"] for msg in request.kwargs["json"]["messages"]] == ["system", "user"]
        assert request.kwargs["timeout"] == 30


def test_override_preserves_vendor_and_normalizes_base(infron_post, monkeypatch):
    monkeypatch.setenv("INFRON_API_BASE", "https://gateway.example/v1/")
    monkeypatch.setenv("INFRON_MODEL", "vendor/custom")
    assert server.call_llm("system", "question") == "MATCH (n) RETURN n"
    assert infron_post.call_args.args[0] == "https://gateway.example/v1/chat/completions"
    assert infron_post.call_args.kwargs["json"]["model"] == "vendor/custom"


def test_requesty_keeps_precedence(infron_post, monkeypatch):
    monkeypatch.setenv("REQUESTY_API_KEY", "requesty-test-key")
    server.call_llm("system", "question")
    assert infron_post.call_args.args[0] == "https://router.requesty.ai/v1/chat/completions"
    assert infron_post.call_args.kwargs["headers"]["Authorization"] == "Bearer requesty-test-key"


def test_infron_http_error(infron_post):
    infron_post.return_value.status_code = 401
    infron_post.return_value.text = "Unauthorized"
    with pytest.raises(RuntimeError, match="Infron API returned error 401"):
        server.call_llm("system", "question")


def test_infron_blank_key(infron_post, monkeypatch):
    monkeypatch.setenv("INFRON_API_KEY", "  ")
    with pytest.raises(ValueError, match="INFRON_API_KEY"):
        server.call_llm("system", "question")
    infron_post.assert_not_called()
