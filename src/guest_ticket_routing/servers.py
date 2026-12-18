"""One FastMCP server per ticket type, so each agent can only see its own tools."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from fastmcp import FastMCP

from . import tools
from .safety import check_in_lifespan
from .tickets import TicketType

TOOLS_BY_TYPE: dict[TicketType, tuple[Callable[..., Any], ...]] = {
    TicketType.SAFETY: (tools.handoff_to_safety_agent,),
    TicketType.REFUND: (tools.lookup_reservation, tools.issue_refund),
    TicketType.REBOOKING: (
        tools.lookup_reservation,
        tools.search_open_listings,
        tools.hold_booking,
        tools.message_host,
    ),
}

READ_ONLY = {tools.lookup_reservation, tools.search_open_listings}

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
        "Look up the reservation, then call issue_refund. issue_refund reads what the "
        "guest wrote and only refunds a clear refund-only request, after a human approves "
        "it. Anything unclear, or anything about safety, goes to a human instead; then "
        "only keep the guest in the loop."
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


def build_server(ticket_type: TicketType) -> FastMCP:
    server = FastMCP(
        f"Stranded guest {ticket_type.value} tools",
        instructions=INSTRUCTIONS[ticket_type],
        lifespan=check_in_lifespan if ticket_type in _SENDS_CHECK_INS else None,
    )
    for fn in TOOLS_BY_TYPE[ticket_type]:
        server.tool(fn, annotations={"readOnlyHint": fn in READ_ONLY, "openWorldHint": False})
    return server


def run_safety() -> None:
    build_server(TicketType.SAFETY).run()


def run_refund() -> None:
    build_server(TicketType.REFUND).run()


def run_rebooking() -> None:
    build_server(TicketType.REBOOKING).run()
