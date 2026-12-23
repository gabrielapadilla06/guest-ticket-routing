"""A chat window for triage, served on this computer only.

    guest-triage-chat        # opens http://127.0.0.1:8765 in the browser

Paste a guest's message, or a whole ticket, and send it. On that first send the
window opens a ticket and passes everything pasted straight to agent 1,
including ticket and reservation numbers such as LIS-TKT-0075 and
RES-2026-10075.

* A pasted ticket row (CSV, with or without its header) or `field: value` lines
  become the ticket, with its own ticket and reservation numbers.
* A message that names a ticket or reservation from the incident file uses
  that reservation.
* Anything else becomes a ticket with only the message. Agent 1 still triages
  it and a safety hand-off still works, but agents 2 and 3 need a reservation.

Agent 1 triages the ticket and hands it to agent 2, 3 or 4. Each time an agent
finishes, the window shows its reply, its tool calls and its outcome.

`expected_outcome`, if the paste has one, is left out of what agent 1 sees and
only used to check agent 1's outcome at the end. Like `guest-triage`, the chat
works on copies of the incident files, and no human approves in the window, so
every refund, hold and booking waits for a human.
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import io
import os
import re
import shutil
import sys
import tempfile
import threading
import unicodedata
import webbrowser
from dataclasses import dataclass, field
from importlib import resources
from pathlib import Path
from typing import Any

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse
from starlette.routing import Route

from . import agents, data, intent, pipeline
from .agents import LLM, AgentRun, ApprovalMode
from .config import get_settings
from .intent import ModelIntentReader
from .openrouter import OpenRouterClient
from .state import iso, utc_now

DEFAULT_PORT = 8765
MAX_PASTE = 20000

TICKET_ID = re.compile(r"\bLIS-TKT-\d{3,}\b", re.IGNORECASE)
RESERVATION_ID = re.compile(r"\bRES-\d{4}-\d{3,}\b", re.IGNORECASE)
SCORING_FIELD = "expected_outcome"

AGENT_TITLES = {
    agents.TRIAGE: "Agent 1 · Triage",
    agents.REBOOKING: "Agent 2 · Rebooking",
    agents.REFUND: "Agent 3 · Refund",
    agents.SAFETY: "Agent 4 · Safety",
}

ROUTE_LABELS = {
    "rebooking": "agent 2, rebooking",
    "refund": "agent 3, refund",
    "human_callback": "agent 4, a callback from a human",
}


def _plain(text: str) -> str:
    """Lower case, no accents, single spaces: for comparing names."""
    decomposed = unicodedata.normalize("NFKD", text)
    stripped = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return " ".join(stripped.casefold().split())


def append_ticket(path: Path, row: dict[str, str]) -> None:
    """Add one ticket to the end of a tickets file, in the file's own line style."""
    raw = path.read_bytes()
    newline = "\r\n" if b"\r\n" in raw else "\n"
    header = next(csv.reader(io.StringIO(raw.decode("utf-8"), newline="")))
    out = io.StringIO(newline="")
    csv.writer(out, lineterminator=newline).writerow([row.get(name, "") for name in header])
    prefix = b"" if raw.endswith(b"\n") else newline.encode()
    with path.open("ab") as f:
        f.write(prefix + out.getvalue().encode("utf-8"))


def tickets_header(path: Path) -> list[str]:
    with path.open(encoding="utf-8", newline="") as f:
        return next(csv.reader(f))


# --- Reading a paste -----------------------------------------------------------------------


@dataclass
class Paste:
    fields: dict[str, str]  # ticket columns found in the paste
    agent_text: str  # what agent 1 sees: the paste, without expected_outcome
    tickets_found: int  # how many ticket rows a CSV paste has
    form: str  # "csv", "fields" or "text"


def _csv_paste(text: str, header: list[str]) -> Paste | None:
    try:
        rows = list(csv.reader(io.StringIO(text.strip(), newline="")))
    except csv.Error:
        return None
    if not rows:
        return None
    first = [cell.strip().lower() for cell in rows[0]]
    if "ticket_id" in first and "guest_message" in first:
        columns = first
        body = [r for r in rows[1:] if any(cell.strip() for cell in r)]
    else:
        columns = header
        body = [r for r in rows if len(r) == len(header) and TICKET_ID.fullmatch(r[0].strip())]
    tickets = [
        {name: value.strip() for name, value in zip(columns, row) if name in header} for row in body
    ]
    if not tickets:
        return None
    shown = [name for name in columns if name in header and name != SCORING_FIELD]
    out = io.StringIO(newline="")
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(shown)
    writer.writerow([tickets[0].get(name, "") for name in shown])
    return Paste(tickets[0], out.getvalue().strip(), len(tickets), "csv")


FIELD_LINE = re.compile(r"^\s*([A-Za-z][A-Za-z _]*?)\s*[:=]\s?(.*)$")


def _field_paste(text: str, header: list[str]) -> Paste | None:
    known = {name.lower(): name for name in header}
    fields: dict[str, str] = {}
    kept: list[str] = []
    current: str | None = None
    for line in text.splitlines():
        match = FIELD_LINE.match(line)
        name = known.get(match.group(1).strip().lower().replace(" ", "_")) if match else None
        if name:
            current = name
            fields[name] = match.group(2).strip().strip('"')
        elif current and line.strip():
            fields[current] = f"{fields[current]}\n{line.strip()}".strip()
        if current != SCORING_FIELD:
            kept.append(line)
    if len(fields) < 2:
        return None
    return Paste(fields, "\n".join(kept).strip(), 1, "fields")


def read_paste(text: str, header: list[str]) -> Paste:
    """Whatever ticket the paste holds: a CSV row, `field: value` lines, or just text."""
    return _csv_paste(text, header) or _field_paste(text, header) or Paste({}, text, 0, "text")


# --- Conversations ---------------------------------------------------------------------


@dataclass
class Conversation:
    ticket: dict[str, str]
    pasted: str
    stage: str = "triage"  # triage, then work, then done
    decision: dict[str, Any] | None = None
    lookup: dict[str, Any] | None = None
    runs: list[AgentRun] = field(default_factory=list)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


class ChatDesk:
    """Opens a ticket from each paste and runs the agents on it one at a time."""

    def __init__(self, llm: LLM, approvals: ApprovalMode = "pending") -> None:
        self.llm = llm
        self.approvals = approvals
        self.conversations: dict[str, Conversation] = {}

    def open_ticket(self, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        text = str(payload.get("text") or "").strip()
        if not text:
            return 400, {"error": "Paste the guest's message or the ticket."}
        if len(text) > MAX_PASTE:
            return 400, {"error": f"The paste is longer than {MAX_PASTE} characters."}

        settings = get_settings()
        header = tickets_header(settings.tickets_csv)
        tickets = data.load_tickets(settings.tickets_csv)
        paste = read_paste(text, header)
        fields = {name: value for name, value in paste.fields.items() if value}
        notes: list[str] = []
        if paste.tickets_found > 1:
            notes.append(
                f"The paste has {paste.tickets_found} tickets. This conversation works the first "
                "one. Send the others one at a time."
            )

        wanted_ticket = (fields.get("ticket_id") or _first(TICKET_ID, text)).upper()
        wanted_reservation = (fields.get("reservation_id") or _first(RESERVATION_ID, text)).upper()
        base = _find(tickets, "ticket_id", wanted_ticket) or _find(tickets, "reservation_id", wanted_reservation)
        if base is None and fields.get("guest_name"):
            named = [t for t in tickets if _plain(t["guest_name"]) == _plain(fields["guest_name"])]
            base = named[0] if len(named) == 1 else None

        empty = {name: "" for name in header}
        pasted_ticket = {**empty, **fields}
        same_message = bool(
            base and base["guest_message"].strip() and base["guest_message"].strip() in text
        )
        if base is not None and not data.has_reservation(pasted_ticket):
            ticket = {**base, **fields}
            source = f"reservation from {base['ticket_id']}"
        else:
            ticket = pasted_ticket
            source = "pasted ticket" if data.has_reservation(ticket) else "no reservation details"

        ticket["guest_message"] = fields.get("guest_message") or paste.agent_text
        ticket["expected_outcome"] = fields.get(SCORING_FIELD) or (base["expected_outcome"] if same_message else "")
        ticket["guest_requested"] = (
            fields.get("guest_requested") or (base["guest_requested"] if same_message else "") or "other"
        )
        ticket["opened_at"] = fields.get("opened_at") or iso(utc_now())
        ticket["reservation_id"] = (fields.get("reservation_id") or ticket.get("reservation_id") or wanted_reservation).upper()
        ticket["ticket_id"] = _new_ticket_id(wanted_ticket, {t["ticket_id"].upper() for t in tickets})
        if wanted_ticket and ticket["ticket_id"] != wanted_ticket:
            notes.append(
                f"{wanted_ticket} is already in this window's tickets, so this conversation works "
                f"it as {ticket['ticket_id']}."
            )
        if SCORING_FIELD in paste.fields:
            notes.append(
                "expected_outcome was left out of what agent 1 sees. The window checks agent 1's "
                "outcome against it at the end."
            )
        if not data.has_reservation(ticket):
            notes.append(
                "There are no reservation details for this ticket. Agent 1 can still triage it and "
                "a safety hand-off still works, but agents 2 and 3 need the reservation."
            )

        append_ticket(settings.tickets_csv, ticket)
        self.conversations[ticket["ticket_id"]] = Conversation(ticket, paste.agent_text)
        return 200, {
            "status": "ticket_created",
            "ticket_id": ticket["ticket_id"],
            "reservation_id": ticket["reservation_id"] or None,
            "guest_name": ticket["guest_name"] or None,
            "guest_language": ticket["guest_language"] or None,
            "source": source,
            "reservation": _reservation_summary(ticket),
            "notes": notes,
            "next_agent": AGENT_TITLES[agents.TRIAGE],
        }

    async def next_step(self, ticket_id: str) -> tuple[int, dict[str, Any]]:
        conversation = self.conversations.get(ticket_id)
        if conversation is None:
            return 404, {"error": f"No chat ticket {ticket_id}."}
        async with conversation.lock:
            if conversation.stage == "triage":
                return 200, await self._triage(conversation)
            if conversation.stage == "work":
                return 200, await self._work(conversation)
            return 409, {"error": "This ticket is finished. Paste the next one."}

    async def _triage(self, conversation: Conversation) -> dict[str, Any]:
        run, decision, lookup = await pipeline.triage(
            conversation.ticket, self.llm, self.approvals, pasted=conversation.pasted
        )
        conversation.runs.append(run)
        conversation.decision, conversation.lookup = decision, lookup
        conversation.stage = "work"
        card = agent_card(run, triage_outcome(decision))
        card["next_agent"] = AGENT_TITLES[decision["routed_to"]]
        return {"card": card, "done": False}

    async def _work(self, conversation: Conversation) -> dict[str, Any]:
        ticket, decision = conversation.ticket, conversation.decision
        if decision["guest_needs"] != "human_callback" and not data.has_reservation(ticket):
            conversation.stage = "done"
            return _no_reservation(conversation)
        run, extra = await pipeline.work(ticket, decision, conversation.lookup, self.llm, self.approvals)
        conversation.stage = "done"
        conversation.runs.append(run)
        record = pipeline.ticket_record(ticket, decision, conversation.runs, extra)
        card = agent_card(run, work_outcome(record), extra_steps=extra)
        return {"card": card, "done": True, "final": final_outcome(record)}


def _first(pattern: re.Pattern, text: str) -> str:
    match = pattern.search(text)
    return match.group(0) if match else ""


def _find(tickets: list[dict[str, str]], column: str, wanted: str) -> dict[str, str] | None:
    if not wanted:
        return None
    return next((t for t in reversed(tickets) if t[column].upper() == wanted), None)


def _new_ticket_id(wanted: str, existing: set[str]) -> str:
    if wanted and wanted not in existing:
        return wanted
    if wanted:
        number = 2
        while f"{wanted}-{number}" in existing:
            number += 1
        return f"{wanted}-{number}"
    number = 1
    while f"CHAT-{number:04d}" in existing:
        number += 1
    return f"CHAT-{number:04d}"


def _reservation_summary(ticket: dict[str, str]) -> dict[str, Any] | None:
    if not data.has_reservation(ticket):
        return None
    return {
        "reservation_id": ticket["reservation_id"],
        "listing": ticket["original_listing_title"] or ticket["original_listing_id"],
        "neighborhood": ticket["neighborhood"],
        "check_in_date": ticket["check_in_date"],
        "check_out_date": ticket["check_out_date"],
        "party_size": int(ticket["party_size"]),
    }


# --- What the window shows ---------------------------------------------------------------


def _tool_calls(steps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    calls = []
    for step in steps:
        if step.get("action") in ("reply", "agent_error"):
            continue
        if step.get("action") == "human_approval":
            calls.append({"tool": "human_approval", "request": step.get("request"), "answer": step.get("answer")})
            continue
        compact = pipeline.compact_step(step)
        entry = {"tool": step.get("action"), "arguments": step.get("arguments"), "result": compact.get("result")}
        if step.get("note"):
            entry["note"] = step["note"]
        if step.get("error"):
            entry["error"] = True
        calls.append(entry)
    return calls


def agent_card(run: AgentRun, outcome: dict[str, Any], *, extra_steps=()) -> dict[str, Any]:
    reply = run.final_text
    if run.agent == agents.TRIAGE and run.decision:
        reply = run.decision.get("reason")
    return {
        "agent": run.agent,
        "title": AGENT_TITLES[run.agent],
        "reply": reply,
        "tool_calls": _tool_calls([*run.steps, *extra_steps]),
        "outcome": outcome,
        "error": run.error,
        "model_calls": run.model_calls,
    }


def triage_outcome(decision: dict[str, Any]) -> dict[str, Any]:
    if decision.get("failed"):
        summary = "Triage could not decide, so a human takes the ticket."
    else:
        summary = f"Handed to {ROUTE_LABELS[decision['guest_needs']]}."
    return {
        "summary": summary,
        "status": "routed",
        "guest_needs": decision["guest_needs"],
        "safety_signals": decision.get("safety_signals", []),
        **({"note": decision["note"]} if decision.get("note") else {}),
    }


STATUS_SUMMARIES = {
    "waiting_for_human": "A human from Trust and Safety has the case. The guest is kept in the loop.",
    "waiting_for_human_approval": "Waiting for a human to approve. Nothing has been refunded, held or booked yet.",
    "booked": "The new home is booked.",
    "refunded": "The refund is issued.",
    "home_on_hold": "A home is on hold. The booking is not confirmed yet.",
    "no_comparable_home": "No comparable home is open, so a full refund is due.",
    "needs_reservation": "There are no reservation details, so nothing could be refunded or rebooked. A human must find the reservation.",
    "not_finished": "The agent did not finish. A human should look at this ticket.",
}


def work_outcome(record: dict[str, Any]) -> dict[str, Any]:
    outcome = {
        "summary": STATUS_SUMMARIES.get(record["final_status"], record["final_status"]),
        "status": record["final_status"],
    }
    if record["human_case"]:
        outcome["human_case"] = record["human_case"]["case_id"]
    return outcome


def final_outcome(record: dict[str, Any]) -> dict[str, Any]:
    expected = record["expected_outcome"] or None
    return {
        "ticket_id": record["ticket_id"],
        "outcome": record["actual_outcome"],
        "expected_outcome": expected,
        "matches_expected": record["actual_outcome"] == expected if expected else None,
        "status": record["final_status"],
        "summary": STATUS_SUMMARIES.get(record["final_status"], record["final_status"]),
        "human_case": record["human_case"],
        "what_happened": record["process_summary"],
    }


def _no_reservation(conversation: Conversation) -> dict[str, Any]:
    """Agent 2 or 3 cannot start without a reservation: say so instead of running it."""
    ticket, decision = conversation.ticket, conversation.decision
    agent = decision["routed_to"]
    record = pipeline.ticket_record(ticket, decision, conversation.runs, [])
    record["final_status"] = "needs_reservation"
    record["process_summary"].append(f"{agent} could not start: the ticket has no reservation details")
    card = {
        "agent": agent,
        "title": AGENT_TITLES[agent],
        "reply": None,
        "tool_calls": [],
        "outcome": {"summary": STATUS_SUMMARIES["needs_reservation"], "status": "needs_reservation"},
        "error": None,
        "model_calls": 0,
    }
    return {"card": card, "done": True, "final": final_outcome(record)}


# --- The web app ------------------------------------------------------------------------


def _page() -> str:
    return resources.files(__package__).joinpath("chat_page.html").read_text(encoding="utf-8")


def create_app(desk: ChatDesk, allowed_hosts: set[str]) -> Starlette:
    """The page and its two API calls. Only answers requests addressed to this
    computer, and only JSON posts, so another website cannot drive the agents."""

    def refused(request: Request) -> JSONResponse | None:
        if request.headers.get("host", "") not in allowed_hosts:
            return JSONResponse({"error": "Unknown host."}, status_code=403)
        if request.method == "POST" and not request.headers.get("content-type", "").startswith("application/json"):
            return JSONResponse({"error": "Send JSON."}, status_code=415)
        return None

    async def page(request: Request):
        return refused(request) or HTMLResponse(_page())

    async def open_ticket(request: Request):
        if (problem := refused(request)) is not None:
            return problem
        try:
            payload = await request.json()
        except ValueError:
            return JSONResponse({"error": "Send JSON."}, status_code=400)
        if not isinstance(payload, dict):
            return JSONResponse({"error": "Send a JSON object."}, status_code=400)
        status, body = desk.open_ticket(payload)
        return JSONResponse(body, status_code=status)

    async def next_step(request: Request):
        if (problem := refused(request)) is not None:
            return problem
        try:
            status, body = await desk.next_step(request.path_params["ticket_id"])
        except Exception as exc:  # show the failure in the window instead of a blank page
            return JSONResponse({"error": f"{type(exc).__name__}: {exc}"}, status_code=500)
        return JSONResponse(body, status_code=status)

    return Starlette(
        routes=[
            Route("/", page),
            Route("/api/tickets", open_ticket, methods=["POST"]),
            Route("/api/tickets/{ticket_id}/next", next_step, methods=["POST"]),
        ]
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="guest-triage-chat", description="A chat window for triage.")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--no-browser", action="store_true", help="Do not open the browser.")
    args = parser.parse_args(argv)

    import uvicorn

    client = OpenRouterClient()
    if not client.has_key():
        print("No OpenRouter API key. Put OPENROUTER_API_KEY=... in .env.local.", file=sys.stderr)
        return 2
    settings = get_settings()
    url = f"http://127.0.0.1:{args.port}"

    with tempfile.TemporaryDirectory(prefix="gtr-chat-", ignore_cleanup_errors=True) as tmp:
        sandbox = Path(tmp)
        shutil.copy2(settings.tickets_csv, sandbox / "tickets.csv")
        shutil.copy2(settings.listings_csv, sandbox / "listings.csv")
        os.environ.update(
            {
                "GTR_TICKETS_CSV": str(sandbox / "tickets.csv"),
                "GTR_LISTINGS_CSV": str(sandbox / "listings.csv"),
                "GTR_STATE_DIR": str(sandbox / "state"),
            }
        )
        intent.set_reader(ModelIntentReader(client))
        app = create_app(ChatDesk(client), {f"127.0.0.1:{args.port}", f"localhost:{args.port}"})
        print(f"Triage chat: {url}  (Ctrl+C to stop)")
        print("It works on copies of the incident files. Nothing you do here changes them.")
        if not args.no_browser:
            threading.Timer(1.0, webbrowser.open, [url]).start()
        uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
