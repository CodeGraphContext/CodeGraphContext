from unittest.mock import MagicMock

import pytest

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
        "REQUESTY_API_KEY",
        "MARTLLM_API_KEY",
        "MARTLLM_API_BASE",
        "MARTLLM_MODEL",
    ):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("MARTLLM_API_KEY", "test-martllm-key")


@pytest.mark.parametrize(
    "base_url,model,expected_url,expected_model",
    [
        (None, None, "https://api.martllm.com/v1/chat/completions", "deepseek/deepseek-v4-flash"),
        (
            "https://api.martllm.com/v1/",
            "qwen/qwen3-coder",
            "https://api.martllm.com/v1/chat/completions",
            "qwen/qwen3-coder",
        ),
    ],
)
def test_martllm_returns_completion_with_configured_connection(
    monkeypatch, base_url, model, expected_url, expected_model
):
    if base_url:
        monkeypatch.setenv("MARTLLM_API_BASE", base_url)
    if model:
        monkeypatch.setenv("MARTLLM_MODEL", model)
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
        "headers": {"Content-Type": "application/json", "Authorization": "Bearer test-martllm-key"},
        "timeout": 30,
    }


@pytest.mark.parametrize(
    "key,expected_host",
    [
        ("OPENAI_API_KEY", "api.openai.com"),
        ("WORLDROUTER_API_KEY", "inference-api.worldrouter.ai"),
        ("REQUESTY_API_KEY", "router.requesty.ai"),
    ],
)
def test_existing_providers_keep_priority_over_martllm(monkeypatch, key, expected_host):
    monkeypatch.setenv(key, "existing-provider-key")
    post = MagicMock()
    post.return_value.status_code = 200
    post.return_value.json.return_value = {"choices": [{"message": {"content": "existing provider"}}]}
    monkeypatch.setattr(server.requests, "post", post)

    assert server.call_llm("system", "user") == "existing provider"
    assert expected_host in post.call_args.args[0]


def test_martllm_http_error_identifies_the_provider(monkeypatch):
    post = MagicMock()
    post.return_value.status_code = 401
    post.return_value.text = "invalid api key"
    monkeypatch.setattr(server.requests, "post", post)

    with pytest.raises(RuntimeError, match="MartLLM API returned error 401"):
        server.call_llm("system", "user")


def test_missing_key_error_mentions_martllm(monkeypatch):
    monkeypatch.delenv("MARTLLM_API_KEY")
    with pytest.raises(ValueError, match="MARTLLM_API_KEY"):
        server.call_llm("system", "user")
