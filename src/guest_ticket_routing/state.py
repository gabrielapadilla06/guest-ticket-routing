"""What the tools have done so far: holds, bookings, refunds, hand-offs and messages.

Kept in one JSON file under the state folder. Every change happens inside a
file lock, so the three servers and the human desk can run at the same time.
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from filelock import FileLock

STATE_FILENAME = "incident_state.json"


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def parse_iso(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def _empty_state() -> dict[str, Any]:
    return {
        "holds": {},  # ticket_id -> hold
        "bookings": {},  # ticket_id -> booking
        "refunds": {},  # ticket_id -> refund
        "handoffs": {},  # case_id -> hand-off case
        "guest_messages": [],  # everything sent to guests
        "host_messages": [],  # everything sent to and received from hosts
        "counters": {},
    }


class StateStore:
    def __init__(self, state_dir: Path) -> None:
        self.state_dir = state_dir
        self.path = state_dir / STATE_FILENAME
        self._lock = FileLock(str(state_dir / (STATE_FILENAME + ".lock")), timeout=30)

    def _load(self) -> dict[str, Any]:
        if not self.path.exists():
            return _empty_state()
        state = json.loads(self.path.read_text(encoding="utf-8"))
        for key, value in _empty_state().items():
            state.setdefault(key, value)
        return state

    def _save(self, state: dict[str, Any]) -> None:
        tmp = self.path.with_name(self.path.name + ".tmp")
        tmp.write_text(json.dumps(state, indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, self.path)

    def read(self) -> dict[str, Any]:
        self.state_dir.mkdir(parents=True, exist_ok=True)
        with self._lock:
            return self._load()

    @contextmanager
    def transaction(self) -> Iterator[dict[str, Any]]:
        """Load, let the caller change the state, then save. Nothing is saved on error."""
        self.state_dir.mkdir(parents=True, exist_ok=True)
        with self._lock:
            state = self._load()
            yield state
            self._save(state)


def next_id(state: dict[str, Any], prefix: str) -> str:
    counters = state["counters"]
    counters[prefix] = counters.get(prefix, 0) + 1
    return f"{prefix}-{counters[prefix]:04d}"


def open_handoff_for(state: dict[str, Any], ticket_id: str) -> dict[str, Any] | None:
    """The hand-off case a human has not closed yet for this ticket, if any."""
    for case in state["handoffs"].values():
        if case["ticket_id"] == ticket_id and case["status"] != "closed":
            return case
    return None


def blocking_reason(state: dict[str, Any], ticket_id: str) -> str | None:
    """Why no refund, hold or booking may happen on this ticket now, if anything blocks it."""
    case = open_handoff_for(state, ticket_id)
    if case is not None:
        return (
            f"Ticket {ticket_id} is with a human ({case['case_id']}). Only the human "
            "decides any refund or booking. Keep the guest in the loop."
        )
    if ticket_id in state["refunds"]:
        return f"Ticket {ticket_id} was already refunded. A refund closes the stay."
    if ticket_id in state["bookings"]:
        booking = state["bookings"][ticket_id]
        return (
            f"Ticket {ticket_id} is already rebooked in {booking['listing_id']}. "
            "One remedy per stay."
        )
    return None


def case_summary(state: dict[str, Any], ticket_id: str) -> dict[str, Any]:
    case = open_handoff_for(state, ticket_id)
    return {
        "hold": state["holds"].get(ticket_id),
        "booking": state["bookings"].get(ticket_id),
        "refund": state["refunds"].get(ticket_id),
        "open_handoff": None
        if case is None
        else {key: case[key] for key in ("case_id", "status", "reason", "created_at")},
    }


def send_guest_message(
    state: dict[str, Any], ticket_id: str, text: str, *, case_id: str | None = None
) -> dict[str, Any]:
    message = {"ticket_id": ticket_id, "case_id": case_id, "sent_at": iso(utc_now()), "text": text}
    state["guest_messages"].append(message)
    return message
