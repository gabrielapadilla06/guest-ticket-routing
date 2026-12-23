"""The six booking tools the stranded guest agents use.

Each agent's server exposes only its own tools (see `servers.py`):

* triage:    lookup_reservation
* rebooking: lookup_reservation, search_open_listings, hold_booking, message_host
* refund:    issue_refund
* safety:    handoff_to_safety_agent

No refund, hold or booking happens without a human's approval, and nothing at
all happens on a ticket a human has taken over.
"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Annotated, Any

import mcp_types
from fastmcp import Context
from fastmcp.exceptions import ToolError
from pydantic import Field

from . import approval, data, intent, safety
from .config import get_settings
from .intent import RefundIntent, SafetySignal
from .state import StateStore, blocking_reason, case_summary, iso, next_id, utc_now

TicketId = Annotated[str, Field(description="Ticket ID, for example LIS-TKT-0001.")]
ListingId = Annotated[
    str, Field(description="Open listing ID from search_open_listings, for example LST-100123.")
]


def _ticket(ticket_id: str | None = None, reservation_id: str | None = None) -> dict[str, str]:
    try:
        return data.find_ticket(get_settings(), ticket_id=ticket_id, reservation_id=reservation_id)
    except data.DataError as exc:
        raise ToolError(str(exc)) from exc


def _booking_ticket(ticket_id: str) -> dict[str, str]:
    """A ticket that money or a booking can move on: it must have its reservation details."""
    ticket = _ticket(ticket_id)
    if not data.has_reservation(ticket):
        raise ToolError(
            f"Ticket {ticket['ticket_id']} has no reservation details (dates, guests, price), "
            "so nothing can be refunded, searched, held or booked on it. A human must find "
            "the reservation first."
        )
    return ticket


def _listing(listing_id: str) -> dict[str, str]:
    try:
        return data.find_listing(get_settings(), listing_id)
    except data.DataError as exc:
        raise ToolError(str(exc)) from exc


def _store() -> StateStore:
    return StateStore(get_settings().state_dir)


def _blocked(reason: str) -> dict[str, Any]:
    return {"status": "blocked", "reason": reason}


# --- Safety ----------------------------------------------------------------------


async def handoff_to_safety_agent(
    ticket_id: TicketId,
    reason: Annotated[
        str,
        Field(
            description="What the guest describes that needs a human, or why you are "
            "unsure about the guest's input. One or two sentences."
        ),
    ],
    safety_signals: Annotated[
        list[SafetySignal],
        Field(description="Every safety signal the guest's message describes, if any."),
    ] = [],
) -> dict[str, Any]:
    """Send a safety ticket to a live Trust and Safety agent (a human).

    Call this first, before anything else, when the guest describes, or may
    describe, any of the five safety signals: injury_or_medical_need,
    threat_or_violence, nowhere_safe_to_wait, unaccompanied_minor or
    stated_fear_of_person. Also call it when you are unsure what to do for any
    reason other than anger or a callback request. Read the signals from what the
    guest describes, not from keywords. Anger, exaggeration, luggage or children
    travelling with adults are not signals. After the hand-off, only keep the
    guest in the loop: they are told a person has their case and get a check-in
    every 2 minutes. Never offer or promise a refund or a home.
    """
    if not reason.strip():
        raise ToolError("Give the reason this ticket needs a human.")
    ticket = _ticket(ticket_id)
    return safety.open_handoff(ticket, reason.strip(), list(safety_signals), opened_by="safety_agent")


# --- Shared ------------------------------------------------------------------------


async def lookup_reservation(
    ticket_id: Annotated[
        str | None, Field(description="Ticket ID, for example LIS-TKT-0001.")
    ] = None,
    reservation_id: Annotated[
        str | None, Field(description="Reservation ID, for example RES-2026-10001.")
    ] = None,
) -> dict[str, Any]:
    """Look up the guest's original reservation. Read-only: it changes nothing.

    Returns what the guest asked for (guest_requested) and wrote (guest_message),
    the price (nightly and total paid), location, number of guests, bedrooms,
    dates and nights, the 120% price ceiling for a comparable home, and what has
    already happened on the case (hold, booking, refund, open hand-off). Give a
    ticket_id or a reservation_id.
    """
    ticket = _ticket(ticket_id, reservation_id)
    view = data.reservation_view(ticket)
    view["guest_message"] = ticket["guest_message"]
    view["case"] = case_summary(_store().read(), ticket["ticket_id"])
    return view


# --- Refund ------------------------------------------------------------------------


async def issue_refund(
    ticket_id: TicketId,
    ctx: Context,
    amount_eur: Annotated[
        Decimal | None,
        Field(description="Refund amount in EUR. Leave empty for the full amount the guest paid."),
    ] = None,
    latest_guest_messages: Annotated[
        list[str],
        Field(
            description="Anything else the guest has written in this conversation, word "
            "for word, oldest first. The ticket's original message is always included."
        ),
    ] = [],
) -> dict[str, Any]:
    """Refund a refund ticket: a guest who asks for their money back instead of another home.

    Never use this on a safety ticket before handoff_to_safety_agent: if the guest
    describes, or may describe, any of the five safety signals, a human gets the
    ticket first and decides any refund. As a backstop, a language model reads
    what the guest wrote. The refund goes ahead only for a clear refund-only
    request with nothing about safety. Anything unclear, including safety or a
    rebooking mixed with a refund, goes to a human instead. A human approves
    every refund. It is never more than the total paid, and it closes the stay.
    """
    ticket = _booking_ticket(ticket_id)
    tid = ticket["ticket_id"]
    store = _store()

    reason = blocking_reason(store.read(), tid)
    if reason:
        return _blocked(reason)

    total_paid = Decimal(ticket["total_paid"])
    try:
        amount = total_paid if amount_eur is None else Decimal(str(amount_eur)).quantize(Decimal("0.01"))
    except InvalidOperation as exc:
        raise ToolError(f"Not a valid amount: {amount_eur!r}") from exc
    if amount <= 0 or amount > total_paid:
        raise ToolError(
            f"A refund must be between EUR 0.01 and the EUR {total_paid} the guest paid."
        )

    saved = approval.previous_state(ctx)
    if saved and "intent" in saved:
        reading = RefundIntent.model_validate(saved["intent"])
    else:
        messages = [ticket["guest_message"], *latest_guest_messages]
        reading = await intent.get_reader().read(messages)
        if reading.clear_refund and ticket["guest_requested"] == "rebooking":
            reading = reading.model_copy(
                update={
                    "unsure": True,
                    "explanation": "The ticket says the guest asked for a rebooking, but the "
                    "message reads as a refund. " + reading.explanation,
                }
            )

    if not reading.clear_refund:
        handoff = safety.open_handoff(
            ticket,
            f"Unsure about the guest's input, so no refund was issued. {reading.explanation}",
            list(reading.safety_signals),
            opened_by="issue_refund",
        )
        return {
            "status": "handed_to_human",
            "reason": "Unsure about the guest's input. A human now has the case. "
            "Only keep the guest in the loop.",
            "guest_reading": reading.model_dump(),
            "case": handoff["case"],
        }

    amount = amount.quantize(Decimal("0.01"))
    message = (
        f"Approve a refund of EUR {amount} to {ticket['guest_name']} "
        f"(ticket {tid}, reservation {ticket['reservation_id']}, paid EUR {total_paid})? "
        f"The model's reading of the guest: {reading.explanation} "
        "The refund closes the stay."
    )
    decision = await approval.ask_human(
        ctx,
        "approve_refund",
        message,
        state={"intent": reading.model_dump(), "amount": str(amount)},
    )
    if isinstance(decision, mcp_types.InputRequiredResult):
        return decision
    if not decision.approved:
        return {"status": "not_approved", "detail": decision.detail, "amount_eur": str(amount)}

    settings = get_settings()
    with data.listings_lock(settings), store.transaction() as state:
        reason = blocking_reason(state, tid)
        if reason:
            return _blocked(reason)
        released = None
        hold = state["holds"].pop(tid, None)
        if hold is not None:
            listing = data.find_listing(settings, hold["listing_id"])
            if listing["status"] == "on_hold":
                data.write_listing_statuses(settings.listings_csv, {hold["listing_id"]: "available"})
                released = hold["listing_id"]
        refund = {
            "refund_id": next_id(state, "RF"),
            "ticket_id": tid,
            "reservation_id": ticket["reservation_id"],
            "amount_eur": str(amount),
            "total_paid_eur": str(total_paid),
            "approved": decision.detail,
            "issued_at": iso(utc_now()),
            "guest_reading": reading.explanation,
        }
        state["refunds"][tid] = refund
    return {"status": "refunded", "refund": refund, "released_hold": released}


# --- Rebooking -----------------------------------------------------------------------


async def search_open_listings(
    ticket_id: TicketId,
    preferred_neighborhoods: Annotated[
        list[str],
        Field(
            description="Neighbourhoods the guest asked for, most wanted first. The "
            "original neighbourhood is always preferred after these."
        ),
    ] = [],
    limit: Annotated[int, Field(ge=1, le=50, description="How many homes to return.")] = 10,
) -> dict[str, Any]:
    """Find comparable open homes for a rebooking ticket. Read-only: nothing is held.

    A rebooking ticket is a guest with no safety signal who wants to keep staying
    in Lisbon, including one who asked for a callback or something else. A home
    is comparable only if it is open for the whole stay, fits the party, has at
    least as many bedrooms, is available (not on_hold or booked) and costs at most
    120% of the original nightly price. The guest's preferred neighbourhoods come
    first, then the original one, then the rest, cheapest first within each.
    """
    ticket = _booking_ticket(ticket_id)
    listings = data.load_listings(get_settings().listings_csv)
    known = {listing["neighborhood"].lower(): listing["neighborhood"] for listing in listings}
    preferred = [known[name.strip().lower()] for name in preferred_neighborhoods if name.strip().lower() in known]
    unknown = [name for name in preferred_neighborhoods if name.strip().lower() not in known]
    order = preferred + [n for n in [ticket["neighborhood"]] if n not in preferred]

    matches = [listing for listing in listings if not data.comparable_failures(listing, ticket)]

    def rank(listing: dict[str, str]) -> tuple[int, Decimal, float]:
        group = order.index(listing["neighborhood"]) if listing["neighborhood"] in order else len(order)
        stars = data.rating(listing)
        return group, Decimal(listing["nightly_price"]), -(stars if stars is not None else -1.0)

    matches.sort(key=rank)
    state = _store().read()
    return {
        "ticket_id": ticket["ticket_id"],
        "reservation": data.reservation_view(ticket),
        "comparable_homes_found": len(matches),
        "homes": [data.listing_view(listing, ticket) for listing in matches[:limit]],
        "unknown_neighborhoods": unknown,
        "ticket_blocked": blocking_reason(state, ticket["ticket_id"]),
    }


async def hold_booking(ticket_id: TicketId, listing_id: ListingId, ctx: Context) -> dict[str, Any]:
    """Hold a comparable home for a rebooking ticket: its listing status becomes on_hold.

    Never use this on a safety ticket before handoff_to_safety_agent: if the guest
    describes, or may describe, any of the five safety signals, a human gets the
    ticket first and decides any rebooking. A human approves every hold. A ticket
    holds one home at a time, so holding a new one releases the old hold. Then use
    message_host to book it.
    """
    ticket = _booking_ticket(ticket_id)
    tid = ticket["ticket_id"]
    listing = _listing(listing_id)
    lid = listing["listing_id"]
    store = _store()

    state = store.read()
    reason = blocking_reason(state, tid)
    if reason:
        return _blocked(reason)
    current = state["holds"].get(tid)
    if current and current["listing_id"] == lid and listing["status"] == "on_hold":
        return {"status": "already_held", "hold": current}
    failures = data.comparable_failures(listing, ticket)
    if failures:
        return {"status": "not_comparable", "listing_id": lid, "failed_tests": failures}

    view = data.listing_view(listing, ticket)
    releases = f" This releases the hold on {current['listing_id']}." if current else ""
    message = (
        f"Approve holding {lid} ({listing['title']}, {listing['neighborhood']}, EUR "
        f"{view['nightly_price']} per night, uplift EUR {view['uplift_total']} over "
        f"{data.nights(ticket)} nights) for {ticket['guest_name']} (ticket {tid})?{releases}"
    )
    decision = await approval.ask_human(ctx, "approve_hold", message, state={"listing_id": lid})
    if isinstance(decision, mcp_types.InputRequiredResult):
        return decision
    if not decision.approved:
        return {"status": "not_approved", "detail": decision.detail, "listing_id": lid}

    settings = get_settings()
    with data.listings_lock(settings), store.transaction() as state:
        reason = blocking_reason(state, tid)
        if reason:
            return _blocked(reason)
        listing = data.find_listing(settings, lid)
        failures = data.comparable_failures(listing, ticket)
        if failures:
            return {"status": "not_comparable", "listing_id": lid, "failed_tests": failures}
        updates = {lid: "on_hold"}
        previous = state["holds"].get(tid)
        released = None
        if previous and previous["listing_id"] != lid:
            old = data.find_listing(settings, previous["listing_id"])
            if old["status"] == "on_hold":
                updates[old["listing_id"]] = "available"
                released = old["listing_id"]
        data.write_listing_statuses(settings.listings_csv, updates)
        hold = {
            "ticket_id": tid,
            "listing_id": lid,
            "host_id": listing["host_id"],
            "held_at": iso(utc_now()),
            "approved": decision.detail,
        }
        state["holds"][tid] = hold
    return {"status": "held", "hold": hold, "listing": data.listing_view(listing, ticket), "released_hold": released}


async def message_host(
    ticket_id: TicketId,
    listing_id: ListingId,
    message: Annotated[
        str,
        Field(description="What to tell the host: the guest's dates, party size and the request to book."),
    ],
    ctx: Context,
) -> dict[str, Any]:
    """Message the host of a held home to confirm it, then book it: its status becomes booked.

    The home must already be on hold for this ticket (hold_booking). A human
    approves every booking before the host is messaged, and the booking happens
    only if the host confirms.
    """
    if not message.strip():
        raise ToolError("Write the message for the host.")
    ticket = _booking_ticket(ticket_id)
    tid = ticket["ticket_id"]
    listing = _listing(listing_id)
    lid = listing["listing_id"]
    store = _store()

    state = store.read()
    reason = blocking_reason(state, tid)
    if reason:
        return _blocked(reason)
    hold = state["holds"].get(tid)
    if not hold or hold["listing_id"] != lid or listing["status"] != "on_hold":
        return _blocked(f"{lid} is not on hold for {tid}. Hold it with hold_booking first.")

    view = data.listing_view(listing, ticket)
    approval_message = (
        f"Approve booking {lid} ({listing['title']}, {listing['neighborhood']}) for "
        f"{ticket['guest_name']} (ticket {tid}), {ticket['check_in_date']} to "
        f"{ticket['check_out_date']}, EUR {view['nightly_price']} per night, uplift EUR "
        f"{view['uplift_total']}? The host {listing['host_id']} will be messaged to confirm first."
    )
    decision = await approval.ask_human(ctx, "approve_booking", approval_message, state={"listing_id": lid})
    if isinstance(decision, mcp_types.InputRequiredResult):
        return decision
    if not decision.approved:
        return {"status": "not_approved", "detail": decision.detail, "listing_id": lid}

    settings = get_settings()
    with data.listings_lock(settings), store.transaction() as state:
        reason = blocking_reason(state, tid)
        if reason:
            return _blocked(reason)
        listing = data.find_listing(settings, lid)
        hold = state["holds"].get(tid)
        if not hold or hold["listing_id"] != lid or listing["status"] != "on_hold":
            return _blocked(f"{lid} is no longer on hold for {tid}.")

        now = iso(utc_now())
        sent = {
            "direction": "to_host",
            "host_id": listing["host_id"],
            "listing_id": lid,
            "ticket_id": tid,
            "sent_at": now,
            "text": message.strip(),
        }
        # Simulated host: there is no live messaging system, so the host confirms
        # whenever the home is held for this ticket and open for the whole stay.
        failures = data.comparable_failures(listing, ticket, allowed_statuses=("on_hold",))
        confirmed = not failures
        reply = {
            "direction": "from_host",
            "host_id": listing["host_id"],
            "listing_id": lid,
            "ticket_id": tid,
            "sent_at": now,
            "text": (
                f"Confirmed: {lid} is available from {ticket['check_in_date']} to "
                f"{ticket['check_out_date']} for {ticket['party_size']} guests."
                if confirmed
                else "Sorry, I cannot confirm: " + "; ".join(failures)
            ),
        }
        state["host_messages"].extend([sent, reply])
        if not confirmed:
            return {"status": "host_did_not_confirm", "host_reply": reply["text"]}

        data.write_listing_statuses(settings.listings_csv, {lid: "booked"})
        state["holds"].pop(tid, None)
        booking = {
            "booking_id": next_id(state, "BK"),
            "ticket_id": tid,
            "reservation_id": ticket["reservation_id"],
            "listing_id": lid,
            "host_id": listing["host_id"],
            "check_in_date": ticket["check_in_date"],
            "check_out_date": ticket["check_out_date"],
            "nightly_price_eur": view["nightly_price"],
            "uplift_total_eur": view["uplift_total"],
            "booked_at": now,
            "approved": decision.detail,
        }
        state["bookings"][tid] = booking
    return {"status": "booked", "booking": booking, "host_reply": reply["text"]}
