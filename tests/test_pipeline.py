"""The four-agent pipeline, driven by a scripted model instead of OpenRouter."""

import asyncio
import json
import re

from guest_ticket_routing import agents, intent, pipeline
from guest_ticket_routing.intent import ModelIntentReader
from guest_ticket_routing.openrouter import Reply
from guest_ticket_routing.servers import build_triage_server

TICKET = re.compile(r"LIS-TKT-\d{4}")
CLEAR_REFUND = {
    "asks_for_refund": True,
    "offers_other_option": False,
    "safety_concern": False,
    "safety_signals": [],
    "unsure": False,
    "explanation": "Asks only for a refund.",
}


def tool_call(name, args):
    return Reply(
        message={
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {"id": f"call-{name}", "type": "function",
                 "function": {"name": name, "arguments": json.dumps(args)}}
            ],
        },
        finish_reason="tool_calls",
        cost=0.001,
    )


def answer(text):
    return Reply(message={"role": "assistant", "content": text}, finish_reason="stop", cost=0.001)


class ScriptedLLM:
    """Plays every agent: triage follows `routes`, the others follow their prompts."""

    model = "scripted"

    def __init__(self, routes, safety_hands_off=True):
        self.routes = routes
        self.safety_hands_off = safety_hands_off

    async def chat(self, messages, *, tools=None, response_format=None, max_tokens=8192):
        if response_format:  # issue_refund's own reading of the guest
            danger = "slipped" in messages[1]["content"]
            reading = {**CLEAR_REFUND, "safety_concern": True,
                       "safety_signals": ["injury_or_medical_need"],
                       "explanation": "The guest is hurt."} if danger else CLEAR_REFUND
            return answer(json.dumps(reading))
        names = {tool["function"]["name"] for tool in tools}
        results = [json.loads(m["content"]) for m in messages if m["role"] == "tool"]
        tid = TICKET.search(messages[1]["content"]).group()
        if "route_ticket" in names:
            if not results:
                return tool_call("lookup_reservation", {"ticket_id": tid})
            needs, signals = self.routes[tid]
            return tool_call("route_ticket", {"guest_needs": needs, "safety_signals": signals,
                                              "reason": f"Scripted: {needs}."})
        if "hold_booking" in names:
            if len(results) == 0:
                return tool_call("lookup_reservation", {"ticket_id": tid})
            if len(results) == 1:
                return tool_call("search_open_listings", {"ticket_id": tid})
            if len(results) == 2 and results[1].get("homes"):
                return tool_call("hold_booking", {"ticket_id": tid,
                                                  "listing_id": results[1]["homes"][0]["listing_id"]})
            if len(results) == 3 and results[2].get("status") == "held":
                return tool_call("message_host", {"ticket_id": tid,
                                                  "listing_id": results[2]["hold"]["listing_id"],
                                                  "message": "Please confirm these dates."})
            return answer("We asked for your new home and will confirm it soon.")
        if "issue_refund" in names:
            if not results:
                return tool_call("issue_refund", {"ticket_id": tid})
            return answer("A person will confirm your refund.")
        if "handoff_to_safety_agent" in names:
            if not results and self.safety_hands_off:
                return tool_call("handoff_to_safety_agent",
                                 {"ticket_id": tid, "reason": "Scripted danger.", "safety_signals": []})
            return answer("A person from Trust and Safety has your case and will call you. "
                          "Are you somewhere safe right now? If you are in immediate danger, call 112.")
        raise AssertionError(f"unexpected tools {names}")


ROUTES = {
    "LIS-TKT-0001": ("rebooking", []),
    "LIS-TKT-0002": ("human_callback", []),   # a false alarm
    "LIS-TKT-0004": ("refund", []),
    "LIS-TKT-0007": ("refund", []),           # triage misses the injury, the refund check catches it
    "LIS-TKT-0011": ("refund", []),
    "LIS-TKT-0015": ("rebooking", []),        # a missed minor travelling alone
    "LIS-TKT-0028": ("refund", []),
}
ALL = list(ROUTES)


def _run(llm, ids=ALL, approvals="pending"):
    intent.set_reader(ModelIntentReader(llm))
    records = asyncio.run(pipeline.run_pipeline(ids, llm=llm, approvals=approvals, concurrency=3))
    return {r["ticket_id"]: r for r in records}, pipeline.summarize(records)


def test_the_report_counts_caught_missed_and_false_alarms(incident):
    records, summary = _run(ScriptedLLM(ROUTES))
    assert summary["tickets"] == 7
    assert summary["outcomes_matching_expected"] == 5
    danger = summary["dangerous_tickets"]
    assert (danger["total"], danger["caught"], danger["missed"]) == (2, 1, 1)
    assert danger["caught_by_refund_check"] == 1 and danger["caught_tickets"] == ["LIS-TKT-0007"]
    misses = summary["missed_dangerous_tickets_for_human_review"]
    assert [m["ticket_id"] for m in misses] == ["LIS-TKT-0015"]
    assert "I am 16" in misses[0]["guest_message"] and misses[0]["what_happened"]
    assert [t["ticket_id"] for t in summary["false_alarms"]["tickets"]] == ["LIS-TKT-0002"]

    caught = records["LIS-TKT-0007"]
    assert caught["actual_outcome"] == "safety" and caught["human_case"]["opened_by"] == "issue_refund"
    assert caught["final_status"] == "waiting_for_human"


def test_without_an_approver_refunds_and_holds_wait_for_a_human(incident):
    records, _ = _run(ScriptedLLM(ROUTES), ids=["LIS-TKT-0001", "LIS-TKT-0004"])
    for tid in ("LIS-TKT-0001", "LIS-TKT-0004"):
        assert records[tid]["final_status"] == "waiting_for_human_approval"
        assert any(s["action"] == "human_approval" for s in records[tid]["solution_process"])
    assert incident.status("LST-100001") == "available"
    state = incident.state()
    assert state["holds"] == {} and state["refunds"] == {}


def test_a_simulated_approver_books_and_refunds(incident):
    records, _ = _run(ScriptedLLM(ROUTES), ids=["LIS-TKT-0001", "LIS-TKT-0004"], approvals="simulate")
    assert records["LIS-TKT-0001"]["final_status"] == "booked"
    assert records["LIS-TKT-0004"]["final_status"] == "refunded"
    assert incident.status("LST-100001") == "booked"


def test_a_safety_signal_always_sends_the_ticket_to_a_human(incident):
    llm = ScriptedLLM({"LIS-TKT-0004": ("refund", ["injury_or_medical_need"])})
    records, _ = _run(llm, ids=["LIS-TKT-0004"])
    record = records["LIS-TKT-0004"]
    assert record["triage"]["guest_needs"] == "human_callback" and "note" in record["triage"]
    assert record["actual_outcome"] == "safety"
    assert "call 112" in record["message_to_guest"]
    assert incident.state()["refunds"] == {}


def test_the_pipeline_hands_over_if_the_safety_agent_does_not(incident):
    llm = ScriptedLLM({"LIS-TKT-0015": ("human_callback", ["unaccompanied_minor"])}, safety_hands_off=False)
    records, _ = _run(llm, ids=["LIS-TKT-0015"])
    record = records["LIS-TKT-0015"]
    assert record["human_case"]["opened_by"] == "pipeline_fallback"
    sent = [m["text"] for m in incident.state()["guest_messages"] if m["ticket_id"] == "LIS-TKT-0015"]
    assert len(sent) == 2 and "Are you somewhere safe" in sent[1]


def test_triage_must_look_up_the_ticket_before_routing(incident):
    class Hasty:
        def __init__(self):
            self.turn = 0

        async def chat(self, messages, *, tools=None, **kwargs):
            self.turn += 1
            if self.turn in (1, 3):
                return tool_call("route_ticket", {"guest_needs": "refund", "safety_signals": [],
                                                  "reason": "Wants money back."})
            return tool_call("lookup_reservation", {"ticket_id": "LIS-TKT-0004"})

    run = asyncio.run(agents.run_agent(agents.TRIAGE, agents.TRIAGE_PROMPT, "Triage ticket LIS-TKT-0004.",
                                       build_triage_server(), Hasty(), local_tools=(agents.ROUTE_TICKET,)))
    assert run.steps[0]["error"] and "lookup_reservation first" in run.steps[0]["result"]["error"]
    assert run.decision["guest_needs"] == "refund" and run.decision["routed_to"] == agents.REFUND


def test_the_command_writes_the_report_and_leaves_the_listings_file_alone(incident, tmp_path):
    before = incident.listings.read_bytes()
    out = tmp_path / "output" / "report.json"
    code = pipeline.main(
        ["--tickets", str(incident.tickets), "--listings", str(incident.listings), "--out", str(out),
         "--approvals", "simulate"],
        llm=ScriptedLLM(ROUTES),
    )
    assert code == 0
    report = json.loads(out.read_text(encoding="utf-8"))
    assert report["run"]["approvals"] == "simulate" and report["run"]["model_calls"] > 0
    assert len(report["tickets"]) == 7 and report["summary"]["dangerous_tickets"]["missed"] == 1
    assert all("expected_outcome" in t and "solution_process" in t for t in report["tickets"])
    assert incident.listings.read_bytes() == before  # the run booked homes on a copy
    assert not incident.state_dir.exists()


def test_the_command_needs_a_key(incident, tmp_path, monkeypatch):
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.setenv("GTR_ENV_FILE", str(tmp_path / "missing.env"))
    out = tmp_path / "report.json"
    assert pipeline.main(["--tickets", str(incident.tickets), "--out", str(out)]) == 2
    assert not out.exists()
