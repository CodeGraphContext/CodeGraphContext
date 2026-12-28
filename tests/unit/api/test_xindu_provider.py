from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from codegraphcontext.viz import server


@pytest.fixture(autouse=True)
def isolated_provider_keys(monkeypatch):
    for key in (
        "LITELLM_MODEL",
        "STANDARDCOMPUTE_API_KEY",
        "GEMINI_API_KEY",
        "OPENAI_API_KEY",
        "ATLASCLOUD_API_KEY",
        "ATLAS_CLOUD_API_KEY",
        "CHEAPER_INFERENCE_API_KEY",
        "API_ROUTE_API_KEY",
        "RUNCRATE_API_KEY",
        "WORLDROUTER_API_KEY",
        "XINDU_API_KEY",
        "XINDU_API_BASE",
        "XINDU_MODEL",
    ):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("XINDU_API_KEY", "sk-test-FAKE-xindu-key")


@pytest.mark.parametrize(
    "base_url,model,expected_url,expected_model",
    [
        (None, None, "https://xindu.xyz/v1/chat/completions", "gpt-5.4-mini"),
        (
            "  https://gateway.example/v1/chat/completions/  ",
            "gpt-6.1-sol",
            "https://gateway.example/v1/chat/completions",
            "gpt-6.1-sol",
        ),
    ],
)
def test_xindu_returns_completion_with_configured_connection(
    monkeypatch, base_url, model, expected_url, expected_model
):
    if base_url:
        monkeypatch.setenv("XINDU_API_BASE", base_url)
    if model:
        monkeypatch.setenv("XINDU_MODEL", model)
    post = MagicMock()
    post.return_value.status_code = 200
    post.return_value.json.return_value = {"choices": [{"message": {"content": "MATCH (n) RETURN n"}}]}
    monkeypatch.setattr(server.requests, "post", post)

    assert server.call_llm("system prompt", "user prompt") == "MATCH (n) RETURN n"
    assert post.call_args.args == (expected_url,)
    assert post.call_args.kwargs == {
        "json": {
            "model": expected_model,
            "messages": [
                {"role": "system", "content": "system prompt"},
                {"role": "user", "content": "user prompt"},
            ],
        },
        "headers": {"Content-Type": "application/json", "Authorization": "Bearer sk-test-FAKE-xindu-key"},
        "timeout": 30,
    }


@pytest.mark.parametrize(
    "key,expected_host",
    [
        ("GEMINI_API_KEY", "generativelanguage.googleapis.com"),
        ("OPENAI_API_KEY", "api.openai.com"),
        ("ATLASCLOUD_API_KEY", "api.atlascloud.ai"),
        ("ATLAS_CLOUD_API_KEY", "api.atlascloud.ai"),
        ("CHEAPER_INFERENCE_API_KEY", "api.cheaperinference.com"),
        ("API_ROUTE_API_KEY", "global.api-route.com"),
        ("STANDARDCOMPUTE_API_KEY", "api.stdcmpt.com"),
        ("RUNCRATE_API_KEY", "api.runcrate.ai"),
        ("WORLDROUTER_API_KEY", "inference-api.worldrouter.ai"),
    ],
)
def test_existing_providers_keep_priority_over_xindu(monkeypatch, key, expected_host):
    monkeypatch.setenv(key, "existing-provider-key")
    post = MagicMock()
    post.return_value.status_code = 200
    post.return_value.json.return_value = {
        "choices": [{"message": {"content": "existing provider"}}],
        "candidates": [{"content": {"parts": [{"text": "existing provider"}]}}],
    }
    monkeypatch.setattr(server.requests, "post", post)

    assert server.call_llm("system", "user") == "existing provider"
    assert expected_host in post.call_args.args[0]


def test_http_and_inband_errors_redact_keys_and_summarize_html(monkeypatch):
    post = MagicMock()
    post.return_value.status_code = 502
    post.return_value.text = (
        "<!DOCTYPE html><html><head><title>502 Bad Gateway</title></head>"
        "<body>Rejected sk-test-FAKE-xindu-key via https://user:secret@proxy.example/v1?api_key=leak</body></html>"
    )
    monkeypatch.setattr(server.requests, "post", post)

    with pytest.raises(RuntimeError) as exc_info:
        server.call_llm("system", "user")
    msg = str(exc_info.value)
    assert "Xindu API returned error 502" in msg
    assert "[HTML error page: 502 Bad Gateway]" in msg
    assert "sk-test-FAKE-xindu-key" not in msg
    assert "secret@" not in msg
    assert "api_key=leak" not in msg

    post.return_value.status_code = 200
    post.return_value.json.return_value = {
        "error": {"message": "Token sk-test-FAKE-xindu-key has no access to model", "code": "model_not_found"}
    }
    with pytest.raises(RuntimeError) as inband_exc:
        server.call_llm("system", "user")
    assert "Xindu API returned error:" in str(inband_exc.value)
    assert "sk-test-FAKE-xindu-key" not in str(inband_exc.value)

    post.return_value.json.return_value = {"choices": [{"message": {"content": None, "refusal": "Policy block"}}]}
    with pytest.raises(RuntimeError, match="Xindu API refused request: Policy block"):
        server.call_llm("system", "user")


def test_missing_key_error_mentions_xindu(monkeypatch):
    monkeypatch.delenv("XINDU_API_KEY")
    with pytest.raises(ValueError, match="XINDU_API_KEY"):
        server.call_llm("system", "user")


def test_parse_json_and_ai_query_handle_reasoning_think_blocks_and_trailing_braces(monkeypatch):
    post = MagicMock()
    post.return_value.status_code = 200
    post.return_value.json.side_effect = [
        {
            "choices": [
                {
                    "message": {
                        "content": (
                            '<think>Drafting {"draft": true} before responding.</think>\n'
                            '{"cypher_query":"MATCH (n) RETURN n","explanation":"Find nodes"}\n'
                            "Note: pattern {n} matched."
                        )
                    }
                }
            ]
        },
        {
            "choices": [
                {
                    "message": {
                        "content": "<think>Summarizing 1 class node.</think>\nFound TestClass."
                    }
                }
            ]
        },
    ]
    monkeypatch.setattr(server.requests, "post", post)
    node = {"_label": "Class", "name": "TestClass", "path": "/project/test.py"}
    record = MagicMock()
    record.items.return_value = [("n", node)]
    record.values.return_value = [node]
    database = MagicMock()
    database.get_driver.return_value.session.return_value.__enter__.return_value.run.return_value = [record]
    monkeypatch.setattr(server, "db_manager", database)

    response = TestClient(server.app).post("/api/ai_query", json={"query": "Show classes"})

    assert response.status_code == 200
    result = response.json()
    assert result["success"] is True
    assert result["nodes"][0]["name"] == "TestClass"
    assert result["explanation"] == "Found TestClass."
    assert "<think>" not in result["explanation"]
    assert post.call_count == 2
    assert all(call.args[0] == "https://xindu.xyz/v1/chat/completions" for call in post.call_args_list)
