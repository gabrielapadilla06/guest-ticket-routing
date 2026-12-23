"""The triage chat window's API, driven by a scripted model instead of OpenRouter."""

import csv
import io

import pytest
from starlette.testclient import TestClient

from scripted import ScriptedLLM
from guest_ticket_routing.chat import ChatDesk, append_ticket, create_app, read_paste, tickets_header
from guest_ticket_routing.data import load_tickets


class RecordingLLM(ScriptedLLM):
    """The scripted model, keeping what each agent was given."""

    def __init__(self, routes=None, **kwargs):
        super().__init__(routes or {}, **kwargs)
        self.inputs = []

    async def chat(self, messages, **kwargs):
        self.inputs.append(messages[1]["content"])
        return await super().chat(messages, **kwargs)


@pytest.fixture
def chat(incident):
    def make(llm):
        return TestClient(create_app(ChatDesk(llm), {"testserver"}))
    return make


def _row_paste(incident, header=True, **changes):
    """A CSV ticket row for a new ticket, built from fixture ticket LIS-TKT-0001."""
    row = {**load_tickets(incident.tickets)[0], "ticket_id": "LIS-TKT-0075",
           "reservation_id": "RES-2026-10075", "guest_name": "Ana Souza", "guest_language": "pt",
           "guest_message": "Cheguei e a reserva foi cancelada. Preciso de outro estudio em Alfama, por favor.",
           **changes}
    out = io.StringIO(newline="")
    writer = csv.writer(out, lineterminator="\n")
    if header:
        writer.writerow(row.keys())
    writer.writerow(row.values())
    return out.getvalue()


def _open(client, text):
    return client.post("/api/tickets", json={"text": text}).json()


def _run(client, ticket_id):
    first = client.post(f"/api/tickets/{ticket_id}/next", json={}).json()
    second = client.post(f"/api/tickets/{ticket_id}/next", json={}).json()
    return first, second


def test_the_page_is_served(chat):
    with chat(RecordingLLM()) as client:
        page = client.get("/")
    assert page.status_code == 200 and "Triage chat" in page.text


def test_a_pasted_ticket_goes_straight_to_agent_1_with_its_numbers(chat, incident):
    llm = RecordingLLM({"LIS-TKT-0075": ("rebooking", [])})
    paste = _row_paste(incident)
    with chat(llm) as client:
        opened = _open(client, paste)
        first, second = _run(client, opened["ticket_id"])

    assert opened["ticket_id"] == "LIS-TKT-0075" and opened["reservation_id"] == "RES-2026-10075"
    assert opened["source"] == "pasted ticket" and opened["guest_name"] == "Ana Souza"
    assert opened["reservation"]["neighborhood"] == "Alfama"
    assert any("expected_outcome was left out" in note for note in opened["notes"])

    to_agent_1 = llm.inputs[0]
    assert "LIS-TKT-0075" in to_agent_1 and "RES-2026-10075" in to_agent_1
    assert "Preciso de outro estudio em Alfama" in to_agent_1
    assert "expected_outcome" not in to_agent_1

    assert first["card"]["agent"] == "agent_1_triage" and first["card"]["next_agent"] == "Agent 2 · Rebooking"
    assert [c["tool"] for c in first["card"]["tool_calls"]] == ["lookup_reservation", "route_ticket"]
    assert second["card"]["agent"] == "agent_2_rebooking" and second["done"]
    assert "human_approval" in [c["tool"] for c in second["card"]["tool_calls"]]
    final = second["final"]
    assert final["outcome"] == "rebooking" and final["expected_outcome"] == "rebooking"
    assert final["matches_expected"] is True and final["status"] == "waiting_for_human_approval"


def test_a_ticket_row_without_its_header_is_read_too(chat, incident):
    with chat(RecordingLLM()) as client:
        opened = _open(client, _row_paste(incident, header=False))
    assert opened["ticket_id"] == "LIS-TKT-0075" and opened["source"] == "pasted ticket"


def test_a_message_naming_a_known_reservation_uses_that_reservation(chat):
    text = "Booking RES-2026-10004: we will drive back to Porto tonight, please refund the two nights."
    llm = RecordingLLM({"CHAT-0001": ("refund", [])})
    with chat(llm) as client:
        opened = _open(client, text)
        assert opened["ticket_id"] == "CHAT-0001" and opened["source"] == "reservation from LIS-TKT-0004"
        assert opened["reservation"]["neighborhood"] == "Graca"
        client.post("/api/tickets/CHAT-0001/next", json={})
    assert text in llm.inputs[0]


def test_unknown_numbers_still_triage_and_reach_a_human_when_needed(chat):
    text = ("ticket_id: LIS-TKT-0075\nreservation_id: RES-2026-10075\nguest_name: Freya Lind\n"
            "guest_message: I am 16, alone, and my phone is on 9%.\nexpected_outcome: safety")
    llm = RecordingLLM({"LIS-TKT-0075": ("human_callback", ["unaccompanied_minor"])})
    with chat(llm) as client:
        opened = _open(client, text)
        first, second = _run(client, opened["ticket_id"])
    assert opened["source"] == "no reservation details" and opened["reservation"] is None
    assert "safety" not in llm.inputs[0].split("<pasted>")[1]
    lookup = first["card"]["tool_calls"][0]
    assert lookup["tool"] == "lookup_reservation" and not lookup.get("error")
    assert second["card"]["tool_calls"][0]["tool"] == "handoff_to_safety_agent"
    assert second["final"]["outcome"] == "safety" and second["final"]["matches_expected"] is True


def test_without_a_reservation_agents_2_and_3_do_not_start(chat):
    text = "LIS-TKT-0080 RES-2026-10080 the host cancelled, we need another flat tonight."
    llm = RecordingLLM({"LIS-TKT-0080": ("rebooking", [])})
    with chat(llm) as client:
        opened = _open(client, text)
        calls_after_triage = None
        first = client.post(f"/api/tickets/{opened['ticket_id']}/next", json={}).json()
        calls_after_triage = len(llm.inputs)
        second = client.post(f"/api/tickets/{opened['ticket_id']}/next", json={}).json()
    assert first["card"]["next_agent"] == "Agent 2 · Rebooking"
    assert second["card"]["outcome"]["status"] == "needs_reservation" and second["final"]["status"] == "needs_reservation"
    assert len(llm.inputs) == calls_after_triage  # agent 2 never ran


def test_a_number_already_in_the_window_gets_its_own_conversation(chat, incident):
    with chat(RecordingLLM()) as client:
        again = _open(client, "LIS-TKT-0001 we are still at the door.")
        third = _open(client, "LIS-TKT-0001 still waiting.")
    assert again["ticket_id"] == "LIS-TKT-0001-2" and third["ticket_id"] == "LIS-TKT-0001-3"
    assert again["source"] == "reservation from LIS-TKT-0001"
    assert any("already in this window's tickets" in note for note in again["notes"])
    assert load_tickets(incident.tickets)[-1]["guest_message"] == "LIS-TKT-0001 still waiting."


def test_the_chat_only_answers_json_on_this_computer(chat):
    with chat(RecordingLLM()) as client:
        assert client.get("/", headers={"host": "evil.example"}).status_code == 403
        assert client.post("/api/tickets", content="hi", headers={"content-type": "text/plain"}).status_code == 415
        assert client.post("/api/tickets", json={"text": "  "}).status_code == 400
        assert client.post("/api/tickets/CHAT-9999/next", json={}).status_code == 404


def test_a_paste_with_several_tickets_works_the_first(incident):
    header = tickets_header(incident.tickets)
    paste = read_paste(_row_paste(incident) + _row_paste(incident, header=False, ticket_id="LIS-TKT-0076"), header)
    assert paste.form == "csv" and paste.tickets_found == 2
    assert paste.fields["ticket_id"] == "LIS-TKT-0075" and "expected_outcome" not in paste.agent_text


def test_plain_text_is_kept_word_for_word(incident):
    text = "Note: we are fine.\nLIS-TKT-0075, please call me."
    paste = read_paste(text, tickets_header(incident.tickets))
    assert paste.form == "text" and paste.agent_text == text and paste.fields == {}


@pytest.mark.parametrize("newline", ["\n", "\r\n"])
def test_a_ticket_is_appended_on_its_own_line(tmp_path, newline):
    path = tmp_path / "tickets.csv"
    path.write_bytes(f"ticket_id,guest_message{newline}T-1,hello".encode())
    append_ticket(path, {"ticket_id": "T-2", "guest_message": "a, b"})
    assert path.read_bytes().decode() == f'ticket_id,guest_message{newline}T-1,hello{newline}T-2,"a, b"{newline}'
