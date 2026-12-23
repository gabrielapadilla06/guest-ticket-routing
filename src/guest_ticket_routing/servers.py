"""One FastMCP server per agent, so each agent can only see its own tools.

* triage (agent 1):    lookup_reservation
* rebooking (agent 2): lookup_reservation, search_open_listings, hold_booking, message_host
* refund (agent 3):    issue_refund
* safety (agent 4):    handoff_to_safety_agent
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from fastmcp import FastMCP

from . import tools
from .safety import check_in_lifespan
from .tickets import TicketType

TRIAGE_TOOLS: tuple[Callable[..., Any], ...] = (tools.lookup_reservation,)

TOOLS_BY_TYPE: dict[TicketType, tuple[Callable[..., Any], ...]] = {
    TicketType.SAFETY: (tools.handoff_to_safety_agent,),
    TicketType.REFUND: (tools.issue_refund,),
    TicketType.REBOOKING: (
        tools.lookup_reservation,
        tools.search_open_listings,
        tools.hold_booking,
        tools.message_host,
    ),
}

READ_ONLY = {tools.lookup_reservation, tools.search_open_listings}

TRIAGE_INSTRUCTIONS = (
    "Tools for the triage agent of the Lisbon check-in incident (16 November 2026). "
    "Look up the ticket's reservation to read what the guest asked for and wrote, then "
    "decide whether the guest needs a rebooking, a refund, or a callback from a human "
    "because they may be in danger."
)

INSTRUCTIONS = {
    TicketType.SAFETY: (
        "Tools for the safety agent of the Lisbon check-in incident (16 November 2026). "
        "A guest on this ticket may be in danger. Call handoff_to_safety_agent first, "
        "before anything else, with the safety signals the guest describes. After that, "
        "only keep the guest in the loop until a human responds: tell them a person has "
        "their case. Never offer or promise a refund or a home."
    ),
    TicketType.REFUND: (
        "Tools for the refund agent of the Lisbon check-in incident (16 November 2026). "
        "Call issue_refund. It reads what the guest wrote and only refunds a clear "
        "refund-only request, after a human approves it. Anything unclear, or anything "
        "about safety, goes to a human instead; then only keep the guest in the loop."
    ),
    TicketType.REBOOKING: (
        "Tools for the rebooking agent of the Lisbon check-in incident (16 November 2026). "
        "Look up the reservation, search for comparable open homes, hold one, then message "
        "the host to confirm and book it. A human approves every hold and every booking. "
        "If the guest describes anything about safety, stop and say the ticket needs the "
        "safety agent."
    ),
}

#: Hand-offs can open from the safety and refund servers, so both send check-ins.
_SENDS_CHECK_INS = {TicketType.SAFETY, TicketType.REFUND}


def _add_tools(server: FastMCP, fns: tuple[Callable[..., Any], ...]) -> FastMCP:
    for fn in fns:
        server.tool(fn, annotations={"readOnlyHint": fn in READ_ONLY, "openWorldHint": False})
    return server


def build_server(ticket_type: TicketType) -> FastMCP:
    server = FastMCP(
        f"Stranded guest {ticket_type.value} tools",
        instructions=INSTRUCTIONS[ticket_type],
        lifespan=check_in_lifespan if ticket_type in _SENDS_CHECK_INS else None,
    )
    return _add_tools(server, TOOLS_BY_TYPE[ticket_type])


def build_triage_server() -> FastMCP:
    server = FastMCP("Stranded guest triage tools", instructions=TRIAGE_INSTRUCTIONS)
    return _add_tools(server, TRIAGE_TOOLS)


def run_triage() -> None:
    build_triage_server().run()


def run_safety() -> None:
    build_server(TicketType.SAFETY).run()


def run_refund() -> None:
    build_server(TicketType.REFUND).run()


def run_rebooking() -> None:
    build_server(TicketType.REBOOKING).run()
