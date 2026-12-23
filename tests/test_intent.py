import asyncio
import json

import httpx2

from guest_ticket_routing.intent import ModelIntentReader, parse_json_object
from guest_ticket_routing.openrouter import DEFAULT_MODEL, OpenRouterClient

CLEAR = {
    "asks_for_refund": True,
    "offers_other_option": False,
    "safety_concern": False,
    "safety_signals": [],
    "unsure": False,
    "explanation": "Asks only for a refund.",
}


def _answer(content, finish_reason="stop", refusal=None):
    return {
        "provider": "Test",
        "choices": [
            {
                "finish_reason": finish_reason,
                "message": {"role": "assistant", "content": content, "refusal": refusal},
            }
        ],
        "usage": {"cost": 0.0001},
    }


def _reader(*responses):
    sent = []
    queue = list(responses)

    def handler(request):
        sent.append(json.loads(request.content))
        status, body = queue.pop(0) if len(queue) > 1 else queue[0]
        return httpx2.Response(status, json=body)

    client = OpenRouterClient(api_key="test-key", transport=httpx2.MockTransport(handler), retry_wait=0)
    return ModelIntentReader(client), sent


def test_reads_a_clear_refund_with_the_json_schema():
    reader, sent = _reader((200, _answer(json.dumps(CLEAR))))
    result = asyncio.run(reader.read(["Please refund us.", "  "]))
    assert result.clear_refund
    body = sent[0]
    assert body["model"] == DEFAULT_MODEL == "qwen/qwen4-35b-a3b"
    assert body["response_format"]["type"] == "json_schema"
    assert body["response_format"]["json_schema"]["strict"] is True
    assert body["provider"] == {"zdr": True, "require_parameters": True}
    content = body["messages"][1]["content"]
    assert content.count("<guest_message>") == 1  # blank messages are left out


def test_a_safety_signal_is_never_a_clear_refund():
    reading = {**CLEAR, "safety_concern": True, "safety_signals": ["threat_or_violence"]}
    reader, _ = _reader((200, _answer(json.dumps(reading))))
    assert not asyncio.run(reader.read(["Refund me, a man followed me."])).clear_refund


def test_an_answer_in_a_json_fence_is_read():
    assert parse_json_object("```json\n" + json.dumps(CLEAR) + "\n```") == CLEAR


def test_refusal_cut_off_and_bad_answers_count_as_unsure():
    for answer in (
        _answer(None, refusal="I can't help with that."),
        _answer("{", finish_reason="length"),
        _answer("not json"),
        _answer(json.dumps({"asks_for_refund": True})),
        _answer(""),
    ):
        reader, _ = _reader((200, answer))
        result = asyncio.run(reader.read(["Refund please."]))
        assert result.unsure and not result.clear_refund


def test_api_failure_counts_as_unsure():
    reader, _ = _reader((401, {"error": {"code": 401, "message": "User not found."}}))
    result = asyncio.run(reader.read(["Refund please."]))
    assert result.unsure and "401" in result.explanation


def test_a_missing_key_counts_as_unsure(monkeypatch, tmp_path):
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.setenv("GTR_ENV_FILE", str(tmp_path / "missing.env"))
    result = asyncio.run(ModelIntentReader(OpenRouterClient()).read(["Refund please."]))
    assert result.unsure and "API key" in result.explanation
