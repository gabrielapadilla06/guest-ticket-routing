import asyncio
import json

import httpx2
import pytest

from guest_ticket_routing.openrouter import OpenRouterClient, OpenRouterError, load_api_key


@pytest.fixture
def no_key_in_env(monkeypatch):
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.delenv("GTR_OPENROUTER_MODEL", raising=False)


def _ok(content="hi"):
    return httpx2.Response(
        200,
        json={
            "provider": "Venice",
            "choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": content}}],
            "usage": {"cost": 0.00002},
        },
    )


def _client(*responses, **kwargs):
    sent = []
    queue = list(responses)

    def handler(request):
        sent.append(request)
        item = queue.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    kwargs.setdefault("api_key", "test-key")
    return OpenRouterClient(transport=httpx2.MockTransport(handler), retry_wait=0, **kwargs), sent


def test_key_comes_from_env_local_with_spaces_around_the_equals(no_key_in_env, tmp_path):
    env = tmp_path / ".env.local"
    env.write_text("# keys\nOPENROUTER_API_KEY =sk-or-test\n", encoding="utf-8")
    assert load_api_key(env) == "sk-or-test"


def test_environment_key_wins_and_a_missing_file_means_no_key(no_key_in_env, monkeypatch, tmp_path):
    assert load_api_key(tmp_path / "nope.env") is None
    monkeypatch.setenv("OPENROUTER_API_KEY", "from-env")
    assert load_api_key(tmp_path / "nope.env") == "from-env"


def test_chat_sends_the_model_the_key_and_the_privacy_preferences(no_key_in_env):
    client, sent = _client(_ok())
    tools = [{"type": "function", "function": {"name": "t", "parameters": {"type": "object"}}}]
    reply = asyncio.run(client.chat([{"role": "user", "content": "x"}], tools=tools))
    body = json.loads(sent[0].content)
    assert sent[0].url.path == "/api/v1/chat/completions"
    assert sent[0].headers["authorization"] == "Bearer test-key"
    assert body["model"] == "qwen/qwen4-35b-a3b"
    assert body["provider"] == {"zdr": True, "require_parameters": True}
    assert body["tools"] == tools and "response_format" not in body
    assert reply.message["content"] == "hi" and reply.cost == 0.00002 and reply.provider == "Venice"


def test_the_model_can_be_changed(no_key_in_env, monkeypatch):
    monkeypatch.setenv("GTR_OPENROUTER_MODEL", "qwen/qwen3-235b-a22b-2507")
    client, sent = _client(_ok())
    asyncio.run(client.chat([{"role": "user", "content": "x"}]))
    assert json.loads(sent[0].content)["model"] == "qwen/qwen3-235b-a22b-2507"


def test_rate_limits_and_network_errors_are_retried(no_key_in_env):
    request = httpx2.Request("POST", "https://openrouter.ai/api/v1/chat/completions")
    client, sent = _client(
        httpx2.Response(429, json={"error": {"code": 429, "message": "Rate limited"}}),
        httpx2.ConnectError("down", request=request),
        _ok("third time"),
    )
    reply = asyncio.run(client.chat([{"role": "user", "content": "x"}]))
    assert reply.message["content"] == "third time" and len(sent) == 3


def test_other_errors_stop_at_once(no_key_in_env):
    client, sent = _client(httpx2.Response(401, json={"error": {"code": 401, "message": "User not found."}}))
    with pytest.raises(OpenRouterError, match="401: User not found"):
        asyncio.run(client.chat([{"role": "user", "content": "x"}]))
    assert len(sent) == 1


def test_no_key_means_no_request(no_key_in_env, monkeypatch, tmp_path):
    monkeypatch.setenv("GTR_ENV_FILE", str(tmp_path / "missing.env"))
    client, sent = _client(_ok(), api_key=None)
    assert not client.has_key()
    with pytest.raises(OpenRouterError, match="No OpenRouter API key"):
        asyncio.run(client.chat([{"role": "user", "content": "x"}]))
    assert sent == []
