"""Handing a case to a human, and keeping the guest in the loop until one replies.

A hand-off opens a case for the Trust and Safety desk and sends the guest a
first message. Until a person takes the case, the guest gets a check-in every
`check_in_seconds` (2 minutes by default). Humans take and close cases with the
`guest-human-desk` command.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import timedelta
from typing import Any

from fastmcp.server.lifespan import lifespan

from .config import get_settings
from .state import (
    StateStore,
    iso,
    next_id,
    open_handoff_for,
    parse_iso,
    send_guest_message,
    utc_now,
)

log = logging.getLogger(__name__)

WAITING = "waiting_for_human"
WITH_HUMAN = "with_human"
CLOSED = "closed"

EMERGENCY_LINE = "If you are in immediate danger, call 112."


def _minutes(seconds: float) -> str:
    if seconds >= 60 and seconds % 60 == 0:
        count = int(seconds // 60)
        return f"{count} minute" + ("" if count == 1 else "s")
    return f"{seconds:g} seconds"


def first_message(check_in_seconds: float) -> str:
    return (
        "A person from our Trust and Safety team now has your case and will reply "
        f"as soon as they can. Until then we will check in with you every "
        f"{_minutes(check_in_seconds)}. {EMERGENCY_LINE}"
    )


def check_in_message(count: int) -> str:
    return (
        f"Check-in {count}: we are still with you. Your case is with our Trust and "
        f"Safety team and a person will reply as soon as they can. {EMERGENCY_LINE}"
    )


def open_handoff(
    ticket: dict[str, str],
    reason: str,
    safety_signals: list[str],
    *,
    opened_by: str,
) -> dict[str, Any]:
    """Open a case for a human, or return the case already open for this ticket."""
    settings = get_settings()
    store = StateStore(settings.state_dir)
    now = utc_now()
    with store.transaction() as state:
        existing = open_handoff_for(state, ticket["ticket_id"])
        if existing is not None:
            return {"status": "already_with_human", "case": existing}
        case_id = next_id(state, "HO")
        case = {
            "case_id": case_id,
            "ticket_id": ticket["ticket_id"],
            "reservation_id": ticket["reservation_id"],
            "guest_name": ticket["guest_name"],
            "reason": reason,
            "safety_signals": sorted(set(safety_signals)),
            "opened_by": opened_by,
            "status": WAITING,
            "created_at": iso(now),
            "check_in_every_seconds": settings.check_in_seconds,
            "check_ins_sent": 0,
            "last_check_in_at": None,
            "next_check_in_at": iso(now + timedelta(seconds=settings.check_in_seconds)),
            "taken_by": None,
            "taken_at": None,
            "closed_at": None,
            "close_note": None,
        }
        state["handoffs"][case_id] = case
        send_guest_message(
            state, ticket["ticket_id"], first_message(settings.check_in_seconds), case_id=case_id
        )
    return {"status": "handed_to_human", "case": case}


def send_due_check_ins() -> int:
    """Send every check-in that is due. Returns how many were sent."""
    settings = get_settings()
    store = StateStore(settings.state_dir)
    if not store.path.exists():
        return 0
    now = utc_now()
    sent = 0
    with store.transaction() as state:
        for case in state["handoffs"].values():
            if case["status"] != WAITING or parse_iso(case["next_check_in_at"]) > now:
                continue
            case["check_ins_sent"] += 1
            case["last_check_in_at"] = iso(now)
            interval = case.get("check_in_every_seconds", settings.check_in_seconds)
            case["next_check_in_at"] = iso(now + timedelta(seconds=interval))
            send_guest_message(
                state,
                case["ticket_id"],
                check_in_message(case["check_ins_sent"]),
                case_id=case["case_id"],
            )
            sent += 1
    return sent


async def run_check_ins() -> None:
    """Keep sending due check-ins until cancelled."""
    while True:
        interval = get_settings().check_in_seconds
        await asyncio.sleep(max(0.05, min(5.0, interval / 4)))
        try:
            await asyncio.to_thread(send_due_check_ins)
        except Exception:  # a bad tick must not stop later check-ins
            log.exception("Sending check-ins failed; trying again on the next tick.")


@lifespan
async def check_in_lifespan(server):
    """Run the check-in loop for as long as the server runs."""
    task = asyncio.create_task(run_check_ins())
    try:
        yield {}
    finally:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass


# --- The human desk ------------------------------------------------------------


def list_cases(include_closed: bool = False) -> list[dict[str, Any]]:
    state = StateStore(get_settings().state_dir).read()
    cases = list(state["handoffs"].values())
    if not include_closed:
        cases = [case for case in cases if case["status"] != CLOSED]
    return sorted(cases, key=lambda case: case["created_at"])


def take_case(case_id: str, human: str) -> dict[str, Any]:
    store = StateStore(get_settings().state_dir)
    with store.transaction() as state:
        case = state["handoffs"].get(case_id)
        if case is None:
            raise KeyError(f"No case {case_id}.")
        if case["status"] == CLOSED:
            raise ValueError(f"Case {case_id} is already closed.")
        case["status"] = WITH_HUMAN
        case["taken_by"] = human
        case["taken_at"] = iso(utc_now())
        send_guest_message(
            state,
            case["ticket_id"],
            f"{human} from our Trust and Safety team has your case now and is replying to you. "
            f"{EMERGENCY_LINE}",
            case_id=case_id,
        )
    return case


def close_case(case_id: str, note: str) -> dict[str, Any]:
    store = StateStore(get_settings().state_dir)
    with store.transaction() as state:
        case = state["handoffs"].get(case_id)
        if case is None:
            raise KeyError(f"No case {case_id}.")
        case["status"] = CLOSED
        case["closed_at"] = iso(utc_now())
        case["close_note"] = note
    return case
