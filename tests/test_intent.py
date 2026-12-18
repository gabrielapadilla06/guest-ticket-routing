import asyncio
import json
from types import SimpleNamespace

import anthropic

from guest_ticket_routing.intent import MODEL, ClaudeIntentReader

CLEAR = {
    "asks_for_refund": True,
    "offers_other_option": False,
    "safety_concern": False,
    "safety_signals": [],
    "unsure": False,
    "explanation": "Asks only for a refund.",
}


class StubMessages:
    def __init__(self, response=None, error=None):
        self.response, self.error, self.kwargs = response, error, None

    async def create(self, **kwargs):
        self.kwargs = kwargs
        if self.error:
            raise self.error
        return self.response


def _reader(response=None, error=None):
    messages = StubMessages(response, error)
    client = SimpleNamespace(beta=SimpleNamespace(messages=messages))
    return ClaudeIntentReader(client), messages


def _response(text, stop_reason="end_turn"):
    return SimpleNamespace(
        stop_reason=stop_reason,
        content=[SimpleNamespace(type="thinking"), SimpleNamespace(type="text", text=text)],
    )


def test_reads_a_clear_refund():
    reader, messages = _reader(_response(json.dumps(CLEAR)))
    result = asyncio.run(reader.read(["Please refund us.", "  "]))
    assert result.clear_refund
    kwargs = messages.kwargs
    assert kwargs["model"] == MODEL == "claude-opus-5-5"
    assert kwargs["output_config"]["format"]["type"] == "json_schema"
    assert kwargs["fallbacks"] == "default"
    content = kwargs["messages"][0]["content"]
    assert content.count("<guest_message>") == 1  # blank messages are left out


def test_a_safety_signal_is_never_a_clear_refund():
    reader, _ = _reader(
        _response(json.dumps({**CLEAR, "safety_concern": True, "safety_signals": ["threat_or_violence"]}))
    )
    assert not asyncio.run(reader.read(["Refund me, a man followed me."])).clear_refund


def test_refusal_cut_off_and_bad_answers_count_as_unsure():
    for response in (
        _response("", stop_reason="refusal"),
        _response("{", stop_reason="max_tokens"),
        _response("not json"),
        _response(json.dumps({"asks_for_refund": True})),
    ):
        reader, _ = _reader(response)
        result = asyncio.run(reader.read(["Refund please."]))
        assert result.unsure and not result.clear_refund


def test_api_failure_counts_as_unsure():
    reader, _ = _reader(error=anthropic.AnthropicError("boom"))
    result = asyncio.run(reader.read(["Refund please."]))
    assert result.unsure and "could not be read" in result.explanation


def test_missing_credentials_count_as_unsure():
    reader, _ = _reader(error=TypeError("Could not resolve authentication method."))
    result = asyncio.run(reader.read(["Refund please."]))
    assert result.unsure and "credentials" in result.explanation
