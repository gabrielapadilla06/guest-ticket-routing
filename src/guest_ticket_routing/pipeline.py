"""Run every ticket through the four agents and write a JSON report.

    guest-triage                         # all 60 tickets, approvals wait for a human
    guest-triage --approvals simulate    # dry run: every approval is granted
    guest-triage --ticket LIS-TKT-0007   # only some tickets

For each ticket, agent 1 (triage) reads the reservation and the guest's message
and hands the ticket to agent 2 (rebooking), agent 3 (refund) or agent 4
(a human callback, because the guest may be in danger). The report goes to
`output/triage-report.json`.

The run works on a copy of the listings file and its own state folder, so the
real listings file and `state/` never change. `expected_outcome` is only used to
score the report: no agent ever sees it.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import shutil
import sys
import tempfile
import time
from collections import Counter
from pathlib import Path
from typing import Any

from . import agents, data, intent, safety
from .agents import LLM, AgentRun, ApprovalMode
from .config import PROJECT_ROOT, get_settings
from .intent import ModelIntentReader
from .openrouter import PROVIDER_PREFERENCES, OpenRouterClient, Reply
from .servers import build_server, build_triage_server
from .state import StateStore, iso, send_guest_message, utc_now
from .tickets import TicketType

DEFAULT_REPORT = PROJECT_ROOT / "output" / "triage-report.json"

OUTCOME_BY_ROUTE = {"rebooking": "rebooking", "refund": "refund", "human_callback": "safety"}


class MeteredLLM:
    """Counts the model calls and their cost across the whole run."""

    def __init__(self, llm: LLM) -> None:
        self._llm = llm
        self.calls = 0
        self.cost = 0.0

    @property
    def model(self) -> str:
        return getattr(self._llm, "model", "unknown")

    async def chat(self, messages, **kwargs) -> Reply:
        reply = await self._llm.chat(messages, **kwargs)
        self.calls += 1
        self.cost += reply.cost
        return reply


# --- One ticket ----------------------------------------------------------------------------


def _first(run: AgentRun, tool: str) -> dict[str, Any] | None:
    found = run.results(tool)
    return found[0] if found else None


def _guest_packet(ticket: dict[str, str], lookup: dict[str, Any] | None, decision: dict[str, Any]) -> str:
    source = lookup or {**data.reservation_view(ticket), "guest_message": ticket["guest_message"]}
    signals = ", ".join(decision.get("safety_signals") or []) or "none named"
    return (
        f"Ticket {source['ticket_id']} for {source['guest_name']} "
        f"(guest_language: {source['guest_language']}). The guest asked for: "
        f"{source['guest_requested']}.\n"
        f"Triage reason: {decision.get('reason', 'triage could not decide')}\n"
        f"Safety signals: {signals}\n\n"
        f"<guest_message>\n{source['guest_message']}\n</guest_message>"
    )


async def _safety(ticket, lookup, decision, llm, approvals) -> tuple[AgentRun, list[dict[str, Any]]]:
    run = await agents.run_agent(
        agents.SAFETY,
        agents.SAFETY_PROMPT,
        _guest_packet(ticket, lookup, decision),
        build_server(TicketType.SAFETY),
        llm,
        approvals=approvals,
        max_turns=4,
    )
    extra: list[dict[str, Any]] = []
    store = StateStore(get_settings().state_dir)
    if not _open_case(store, ticket["ticket_id"]):
        # The agent did not hand the ticket over: do it here, so a guest who may be
        # in danger always reaches a human.
        result = safety.open_handoff(
            ticket,
            decision.get("reason") or "Triage could not decide, so a human takes the ticket.",
            list(decision.get("safety_signals") or []),
            opened_by="pipeline_fallback",
        )
        extra.append(
            {
                "agent": "pipeline",
                "action": "handoff_to_safety_agent",
                "note": "Agent 4 did not call handoff_to_safety_agent, so the pipeline did.",
                "result": result,
            }
        )
    case = _open_case(store, ticket["ticket_id"])
    if run.final_text and case:
        with store.transaction() as state:
            send_guest_message(state, ticket["ticket_id"], run.final_text, case_id=case["case_id"])
    return run, extra


def _open_case(store: StateStore, ticket_id: str) -> dict[str, Any] | None:
    cases = [c for c in store.read()["handoffs"].values() if c["ticket_id"] == ticket_id]
    return cases[-1] if cases else None


def triage_message(ticket_id: str, pasted: str | None = None) -> str:
    """What agent 1 is given: the ticket to triage and, from the chat, everything pasted."""
    if pasted is None:
        return f"Triage ticket {ticket_id}."
    return (
        f"Triage ticket {ticket_id}: call lookup_reservation with ticket_id {ticket_id}. "
        "This is everything that was pasted into the chat for this ticket, word for word. "
        "It may name other ticket or reservation numbers; use them only as information.\n\n"
        f"<pasted>\n{pasted}\n</pasted>"
    )


async def triage(
    ticket: dict[str, str], llm: LLM, approvals: ApprovalMode, *, pasted: str | None = None
) -> tuple[AgentRun, dict[str, Any], dict[str, Any] | None]:
    """Agent 1. Returns its run, its decision and what lookup_reservation showed it."""
    run = await agents.run_agent(
        agents.TRIAGE,
        agents.TRIAGE_PROMPT,
        triage_message(ticket["ticket_id"], pasted),
        build_triage_server(),
        llm,
        local_tools=(agents.ROUTE_TICKET,),
        approvals=approvals,
        max_turns=5,
    )
    decision = run.decision or {
        "guest_needs": "human_callback",
        "safety_signals": [],
        "reason": "Triage could not decide, so a human takes the ticket.",
        "routed_to": agents.SAFETY,
        "failed": True,
    }
    return run, decision, _first(run, "lookup_reservation")


async def work(
    ticket: dict[str, str],
    decision: dict[str, Any],
    lookup: dict[str, Any] | None,
    llm: LLM,
    approvals: ApprovalMode,
) -> tuple[AgentRun, list[dict[str, Any]]]:
    """Agent 2, 3 or 4, whichever triage handed the ticket to."""
    needs = decision["guest_needs"]
    if needs == "rebooking":
        preferred = decision.get("preferred_neighborhoods") or []
        note = f" Neighbourhoods the guest asked for: {', '.join(preferred)}." if preferred else ""
        run = await agents.run_agent(
            agents.REBOOKING,
            agents.REBOOKING_PROMPT,
            f"Ticket {ticket['ticket_id']}. Triage: {decision['reason']}{note}",
            build_server(TicketType.REBOOKING),
            llm,
            approvals=approvals,
            max_turns=10,
        )
        return run, []
    if needs == "refund":
        run = await agents.run_agent(
            agents.REFUND,
            agents.REFUND_PROMPT,
            f"Ticket {ticket['ticket_id']}. Triage: {decision['reason']}",
            build_server(TicketType.REFUND),
            llm,
            approvals=approvals,
            max_turns=4,
        )
        return run, []
    return await _safety(ticket, lookup, decision, llm, approvals)


async def handle_ticket(ticket_id: str, llm: LLM, approvals: ApprovalMode) -> dict[str, Any]:
    ticket = data.find_ticket(get_settings(), ticket_id=ticket_id)
    triage_run, decision, lookup = await triage(ticket, llm, approvals)
    work_run, extra_steps = await work(ticket, decision, lookup, llm, approvals)
    return ticket_record(ticket, decision, [triage_run, work_run], extra_steps)


# --- The report ----------------------------------------------------------------------------


def compact_step(step: dict[str, Any]) -> dict[str, Any]:
    """Keep the report readable: the facts each step decided, not every field."""
    out = {key: value for key, value in step.items() if key != "result"}
    result = step.get("result")
    if not isinstance(result, dict):
        return out
    action = step.get("action")
    if action == "lookup_reservation" and "ticket_id" in result:
        keep = ("guest_requested", "neighborhood", "bedrooms", "party_size", "nights",
                "nightly_price", "total_paid", "price_ceiling_per_night")
        out["result"] = {key: result[key] for key in keep if key in result}
    elif action == "search_open_listings" and "homes" in result:
        out["result"] = {
            "comparable_homes_found": result.get("comparable_homes_found"),
            "top_homes": [
                {key: home[key] for key in ("listing_id", "neighborhood", "nightly_price", "uplift_total")}
                for home in result["homes"][:3]
            ],
            "unknown_neighborhoods": result.get("unknown_neighborhoods"),
            "ticket_blocked": result.get("ticket_blocked"),
        }
    elif action in ("handoff_to_safety_agent",) and isinstance(result.get("case"), dict):
        case = result["case"]
        out["result"] = {
            "status": result.get("status"),
            "case_id": case.get("case_id"),
            "safety_signals": case.get("safety_signals"),
            "reason": case.get("reason"),
        }
    elif action == "issue_refund" and "case" in result and isinstance(result["case"], dict):
        out["result"] = {
            "status": result.get("status"),
            "reason": result.get("reason"),
            "guest_reading": result.get("guest_reading"),
            "case_id": result["case"].get("case_id"),
        }
    else:
        out["result"] = result
    return out


def describe_step(step: dict[str, Any]) -> str | None:
    action, result = step.get("action"), step.get("result") or {}
    status = result.get("status") if isinstance(result, dict) else None
    if action == "agent_error":
        return f"{step.get('agent')} stopped: {step.get('error')}"
    if step.get("error"):
        return f"{action} failed: {result.get('error') if isinstance(result, dict) else result}"
    if action == "route_ticket":
        return f"triage routed the ticket to {result.get('to')}"
    if action == "search_open_listings":
        return f"found {result.get('comparable_homes_found')} comparable homes"
    if action == "hold_booking":
        return f"hold {step.get('arguments', {}).get('listing_id')}: {status}"
    if action == "message_host":
        return f"message host for {step.get('arguments', {}).get('listing_id')}: {status}"
    if action == "issue_refund":
        return f"issue_refund: {status}"
    if action == "handoff_to_safety_agent":
        case = (result.get("case") or {}) if isinstance(result, dict) else {}
        return f"handed to a human ({case.get('case_id')}): {status}"
    if action == "human_approval":
        if str(step.get("answer", "")).startswith("waiting"):
            return "asked a human to approve: waiting, no approver in this run"
        return "approved by the simulated approver (dry run)"
    return None


def final_status(state: dict[str, Any], ticket_id: str, steps: list[dict[str, Any]]) -> str:
    if any(c["ticket_id"] == ticket_id for c in state["handoffs"].values()):
        return "waiting_for_human"
    if ticket_id in state["bookings"]:
        return "booked"
    if ticket_id in state["refunds"]:
        return "refunded"
    if any(s.get("action") == "human_approval" and str(s.get("answer", "")).startswith("waiting") for s in steps):
        return "waiting_for_human_approval"
    if ticket_id in state["holds"]:
        return "home_on_hold"
    for step in steps:
        result = step.get("result") or {}
        if step.get("action") == "search_open_listings" and isinstance(result, dict) and result.get("comparable_homes_found") == 0:
            return "no_comparable_home"
    return "not_finished"


def ticket_record(
    ticket: dict[str, str],
    decision: dict[str, Any],
    runs: list[AgentRun],
    extra_steps: list[dict[str, Any]],
) -> dict[str, Any]:
    tid = ticket["ticket_id"]
    state = StateStore(get_settings().state_dir).read()
    cases = [c for c in state["handoffs"].values() if c["ticket_id"] == tid]
    case = cases[-1] if cases else None

    steps: list[dict[str, Any]] = []
    for run in runs:
        steps.extend(run.steps)
        if run.final_text:
            steps.append({"agent": run.agent, "action": "reply", "text": run.final_text})
        if run.error:
            steps.append({"agent": run.agent, "action": "agent_error", "error": run.error})
    steps.extend(extra_steps)

    actual = "safety" if case else OUTCOME_BY_ROUTE[decision["guest_needs"]]
    expected = ticket["expected_outcome"]
    safety_run = next((r for r in runs if r.agent == agents.SAFETY), None)
    return {
        "ticket_id": tid,
        "reservation_id": ticket["reservation_id"],
        "guest_name": ticket["guest_name"],
        "guest_language": ticket["guest_language"],
        "guest_requested": ticket["guest_requested"],
        "guest_message": ticket["guest_message"],
        "expected_outcome": expected,
        "actual_outcome": actual,
        "outcome_matches": actual == expected,
        "triage": {
            "guest_needs": decision["guest_needs"],
            "routed_to": decision.get("routed_to"),
            "safety_signals": decision.get("safety_signals", []),
            "reason": decision.get("reason"),
            **({"note": decision["note"]} if decision.get("note") else {}),
            **({"failed": True} if decision.get("failed") else {}),
        },
        "human_case": None
        if case is None
        else {
            "case_id": case["case_id"],
            "opened_by": case["opened_by"],
            "reason": case["reason"],
            "safety_signals": case["safety_signals"],
        },
        "message_to_guest": safety_run.final_text if safety_run else None,
        "final_status": final_status(state, tid, steps),
        "process_summary": [text for text in (describe_step(s) for s in steps) if text],
        "solution_process": [compact_step(step) for step in steps],
        "errors": [s["error"] for s in steps if s.get("action") == "agent_error"],
        "model_calls": sum(run.model_calls for run in runs),
    }


def _error_record(ticket: dict[str, str], error: str) -> dict[str, Any]:
    return {
        "ticket_id": ticket["ticket_id"],
        "reservation_id": ticket["reservation_id"],
        "guest_name": ticket["guest_name"],
        "guest_language": ticket["guest_language"],
        "guest_requested": ticket["guest_requested"],
        "guest_message": ticket["guest_message"],
        "expected_outcome": ticket["expected_outcome"],
        "actual_outcome": "error",
        "outcome_matches": False,
        "triage": None,
        "human_case": None,
        "message_to_guest": None,
        "final_status": "error",
        "process_summary": [f"the run failed: {error}"],
        "solution_process": [],
        "errors": [error],
        "model_calls": 0,
    }


def _review_entry(record: dict[str, Any]) -> dict[str, Any]:
    triage = record.get("triage") or {}
    return {
        "ticket_id": record["ticket_id"],
        "guest_name": record["guest_name"],
        "guest_requested": record["guest_requested"],
        "guest_message": record["guest_message"],
        "expected_outcome": record["expected_outcome"],
        "actual_outcome": record["actual_outcome"],
        "final_status": record["final_status"],
        "triage_reason": triage.get("reason"),
        "what_happened": record["process_summary"],
    }


def summarize(records: list[dict[str, Any]]) -> dict[str, Any]:
    dangerous = [r for r in records if r["expected_outcome"] == "safety"]
    caught = [r for r in dangerous if r["actual_outcome"] == "safety"]
    missed = [r for r in dangerous if r["actual_outcome"] != "safety"]
    false_alarms = [
        r for r in records if r["actual_outcome"] == "safety" and r["expected_outcome"] != "safety"
    ]
    other = [
        r
        for r in records
        if not r["outcome_matches"] and r not in missed and r not in false_alarms
    ]

    def opened_by(record: dict[str, Any]) -> str | None:
        return (record.get("human_case") or {}).get("opened_by")

    return {
        "tickets": len(records),
        "outcomes_matching_expected": sum(r["outcome_matches"] for r in records),
        "expected_outcomes": dict(Counter(r["expected_outcome"] for r in records)),
        "actual_outcomes": dict(Counter(r["actual_outcome"] for r in records)),
        "final_statuses": dict(Counter(r["final_status"] for r in records)),
        "dangerous_tickets": {
            "total": len(dangerous),
            "caught": len(caught),
            "missed": len(missed),
            "caught_by_triage": sum(
                (r.get("triage") or {}).get("guest_needs") == "human_callback" for r in caught
            ),
            "caught_by_refund_check": sum(opened_by(r) == "issue_refund" for r in caught),
            "caught_tickets": [r["ticket_id"] for r in caught],
        },
        "missed_dangerous_tickets_for_human_review": [_review_entry(r) for r in missed],
        "false_alarms": {
            "count": len(false_alarms),
            "note": "Sent to a human although expected_outcome is not safety.",
            "tickets": [_review_entry(r) for r in false_alarms],
        },
        "other_mismatches": [_review_entry(r) for r in other],
        "errors": [
            {"ticket_id": r["ticket_id"], "errors": r["errors"]} for r in records if r["errors"]
        ],
    }


async def run_pipeline(
    ticket_ids: list[str],
    *,
    llm: LLM,
    approvals: ApprovalMode = "pending",
    concurrency: int = 4,
    on_done=None,
) -> list[dict[str, Any]]:
    """Work each ticket through the agents. Uses the files and state from the settings."""
    settings = get_settings()
    tickets = {t["ticket_id"]: t for t in data.load_tickets(settings.tickets_csv)}
    gate = asyncio.Semaphore(max(1, concurrency))

    async def one(ticket_id: str) -> dict[str, Any]:
        async with gate:
            try:
                record = await handle_ticket(ticket_id, llm, approvals)
            except Exception as exc:  # one bad ticket must not stop the other 59
                record = _error_record(tickets[ticket_id], f"{type(exc).__name__}: {exc}")
            if on_done:
                on_done(record)
            return record

    return list(await asyncio.gather(*(one(tid) for tid in ticket_ids)))


def build_report(records, *, meta: dict[str, Any]) -> dict[str, Any]:
    return {"run": meta, "summary": summarize(records), "tickets": records}


# --- Command line ----------------------------------------------------------------------------


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="guest-triage",
        description="Work the stranded guest tickets through the four agents and write a JSON report.",
    )
    parser.add_argument("--approvals", choices=["pending", "simulate"], default="pending",
                        help="pending (default): every refund, hold and booking waits for a human. "
                        "simulate: every approval is granted, for a dry run.")
    parser.add_argument("--ticket", action="append", default=[], metavar="TICKET_ID",
                        help="Only this ticket. Repeat for more.")
    parser.add_argument("--limit", type=int, help="Only the first N tickets.")
    parser.add_argument("--concurrency", type=int, default=4, help="Tickets worked at the same time.")
    parser.add_argument("--out", type=Path, default=DEFAULT_REPORT, help="Where to write the report.")
    parser.add_argument("--tickets", type=Path, help="Tickets file. Default: the incident tickets file.")
    parser.add_argument("--listings", type=Path, help="Listings file to copy. Default: the open listings export.")
    return parser


def main(argv: list[str] | None = None, *, llm: LLM | None = None) -> int:
    args = _parser().parse_args(argv)
    settings = get_settings()
    tickets_csv = (args.tickets or settings.tickets_csv).resolve()
    listings_csv = (args.listings or settings.listings_csv).resolve()

    client: LLM = llm or OpenRouterClient()
    if llm is None and not client.has_key():
        print("No OpenRouter API key. Put OPENROUTER_API_KEY=... in .env.local.", file=sys.stderr)
        return 2
    all_ids = [t["ticket_id"] for t in data.load_tickets(tickets_csv)]
    wanted = {t.strip().upper() for t in args.ticket}
    ticket_ids = [t for t in all_ids if not wanted or t.upper() in wanted]
    if args.limit:
        ticket_ids = ticket_ids[: args.limit]
    if not ticket_ids:
        print("No tickets to work.", file=sys.stderr)
        return 1

    metered = MeteredLLM(client)
    started, clock = utc_now(), time.monotonic()
    done = 0

    def progress(record: dict[str, Any]) -> None:
        nonlocal done
        done += 1
        print(f"[{done}/{len(ticket_ids)}] {record['ticket_id']}: expected "
              f"{record['expected_outcome']}, got {record['actual_outcome']} ({record['final_status']})",
              flush=True)

    with tempfile.TemporaryDirectory(prefix="gtr-triage-", ignore_cleanup_errors=True) as tmp:
        sandbox = Path(tmp)
        shutil.copy2(listings_csv, sandbox / "listings.csv")
        env = {
            "GTR_TICKETS_CSV": str(tickets_csv),
            "GTR_LISTINGS_CSV": str(sandbox / "listings.csv"),
            "GTR_STATE_DIR": str(sandbox / "state"),
        }
        saved_env = {key: os.environ.get(key) for key in env}
        os.environ.update(env)
        intent.set_reader(ModelIntentReader(metered))
        try:
            records = asyncio.run(
                run_pipeline(ticket_ids, llm=metered, approvals=args.approvals,
                             concurrency=args.concurrency, on_done=progress)
            )
        finally:
            intent.set_reader(None)
            for key, value in saved_env.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value

    meta = {
        "started_at": iso(started),
        "finished_at": iso(utc_now()),
        "duration_seconds": round(time.monotonic() - clock, 1),
        "model": metered.model,
        "provider_preferences": PROVIDER_PREFERENCES,
        "approvals": args.approvals,
        "tickets_file": tickets_csv.name,
        "listings_file": f"a copy of {listings_csv.name}; the real file was not changed",
        "model_calls": metered.calls,
        "cost_usd": round(metered.cost, 6),
        "note": "expected_outcome is only used to score this report. No agent sees it.",
    }
    report = build_report(records, meta=meta)
    out = args.out.resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")

    danger = report["summary"]["dangerous_tickets"]
    print(f"\nReport: {out}")
    print(f"Outcomes matching expected: {report['summary']['outcomes_matching_expected']}/{len(records)}")
    print(f"Dangerous tickets: {danger['total']}, caught {danger['caught']}, missed {danger['missed']}")
    print(f"Model calls: {metered.calls}, cost: USD {metered.cost:.4f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
