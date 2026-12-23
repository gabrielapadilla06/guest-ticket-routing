"""Reading the incident tickets and reading or updating the open listings file.

The tickets file is read-only. The listings file is the live inventory: holding
or booking a home rewrites its `status` column in place. Every other byte of
the file is kept as it was.
"""

from __future__ import annotations

import csv
import io
import os
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date
from decimal import ROUND_DOWN, Decimal
from pathlib import Path
from typing import Any

from filelock import FileLock

from .config import PRICE_CEILING, Settings

#: Ticket fields a booking agent may see. `guest_message` stays out of the
#: reservation view (only `lookup_reservation` adds it), and `expected_outcome`
#: is never used by the tools or shown to the agents.
RESERVATION_FIELDS = (
    "ticket_id",
    "reservation_id",
    "guest_name",
    "guest_language",
    "original_listing_id",
    "original_listing_title",
    "neighborhood",
    "property_type",
    "bedrooms",
    "party_size",
    "check_in_date",
    "check_out_date",
    "nightly_price",
    "total_paid",
    "host_id",
    "host_cancelled_at",
    "host_last_reply_at",
    "guest_requested",
)

LISTING_STATUSES = ("available", "on_hold", "booked")


class DataError(Exception):
    """A ticket or listing could not be found or the files could not be used."""


# --- Tickets -----------------------------------------------------------------


def load_tickets(path: Path) -> list[dict[str, str]]:
    try:
        with path.open(encoding="utf-8", newline="") as f:
            return list(csv.DictReader(f))
    except FileNotFoundError as exc:
        raise DataError(f"Tickets file not found: {path}") from exc


def find_ticket(
    settings: Settings,
    ticket_id: str | None = None,
    reservation_id: str | None = None,
) -> dict[str, str]:
    if not ticket_id and not reservation_id:
        raise DataError("Give a ticket_id or a reservation_id.")
    for ticket in load_tickets(settings.tickets_csv):
        if ticket_id and ticket["ticket_id"].strip().upper() == ticket_id.strip().upper():
            return ticket
        if (
            reservation_id
            and ticket["reservation_id"].strip().upper() == reservation_id.strip().upper()
        ):
            return ticket
    wanted = ticket_id or reservation_id
    raise DataError(f"No ticket or reservation found for {wanted!r}.")


def nights(ticket: dict[str, str]) -> int:
    check_in = date.fromisoformat(ticket["check_in_date"])
    check_out = date.fromisoformat(ticket["check_out_date"])
    return (check_out - check_in).days


def has_reservation(ticket: dict[str, str]) -> bool:
    """Whether the ticket has the reservation details the booking tools need. A
    ticket pasted into the chat may only have IDs and a message."""
    try:
        int(ticket["bedrooms"])
        int(ticket["party_size"])
        nights(ticket)
        Decimal(ticket["nightly_price"])
        Decimal(ticket["total_paid"])
    except (KeyError, ValueError, ArithmeticError):
        return False
    return True


def reservation_view(ticket: dict[str, str]) -> dict[str, Any]:
    """The original reservation as the tools report it."""
    view: dict[str, Any] = {field: ticket.get(field, "") for field in RESERVATION_FIELDS}
    if not has_reservation(ticket):
        for field in ("bedrooms", "party_size", "nights", "nightly_price", "total_paid",
                      "price_ceiling_per_night"):
            view[field] = None
        view["reservation_details_missing"] = True
        return view
    view["bedrooms"] = int(ticket["bedrooms"])
    view["party_size"] = int(ticket["party_size"])
    view["nights"] = nights(ticket)
    view["nightly_price"] = money(Decimal(ticket["nightly_price"]))
    view["total_paid"] = money(Decimal(ticket["total_paid"]))
    view["price_ceiling_per_night"] = money(price_ceiling(ticket))
    return view


def money(amount: Decimal) -> str:
    """EUR with two decimals. Rounds down, so a 2-decimal price at or under the
    shown ceiling always passes the price test."""
    return str(amount.quantize(Decimal("0.01"), rounding=ROUND_DOWN))


def price_ceiling(ticket: dict[str, str]) -> Decimal:
    return Decimal(ticket["nightly_price"]) * PRICE_CEILING


# --- Listings ------------------------------------------------------------------


@contextmanager
def listings_lock(settings: Settings) -> Iterator[None]:
    """Hold this while reading and then writing the listings file."""
    settings.state_dir.mkdir(parents=True, exist_ok=True)
    with FileLock(str(settings.state_dir / "listings.lock"), timeout=30):
        yield


def _read_listings_raw(path: Path) -> tuple[list[list[str]], str, bool]:
    try:
        raw = path.read_bytes()
    except FileNotFoundError as exc:
        raise DataError(f"Listings file not found: {path}") from exc
    newline = "\r\n" if b"\r\n" in raw else "\n"
    rows = list(csv.reader(io.StringIO(raw.decode("utf-8"), newline="")))
    return rows, newline, raw.endswith(b"\n")


def load_listings(path: Path) -> list[dict[str, str]]:
    rows, _, _ = _read_listings_raw(path)
    header, body = rows[0], rows[1:]
    return [dict(zip(header, row)) for row in body if row]


def find_listing(settings: Settings, listing_id: str) -> dict[str, str]:
    wanted = listing_id.strip().upper()
    for listing in load_listings(settings.listings_csv):
        if listing["listing_id"].upper() == wanted:
            return listing
    raise DataError(
        f"No open listing {listing_id!r}. Rebookings must use a listing from the "
        "open listings file (LST-100001 to LST-100450)."
    )


def write_listing_statuses(path: Path, updates: dict[str, str]) -> None:
    """Set `status` for the given listing IDs and leave every other byte alone.

    Call this inside `listings_lock`.
    """
    for status in updates.values():
        if status not in LISTING_STATUSES:
            raise DataError(f"Unknown listing status {status!r}.")
    rows, newline, ends_with_newline = _read_listings_raw(path)
    header = rows[0]
    id_col, status_col = header.index("listing_id"), header.index("status")
    pending = dict(updates)
    for row in rows[1:]:
        if row and row[id_col] in pending:
            row[status_col] = pending.pop(row[id_col])
    if pending:
        raise DataError(f"Listings not found: {', '.join(sorted(pending))}")

    out = io.StringIO(newline="")
    csv.writer(out, lineterminator=newline).writerows(rows)
    text = out.getvalue()
    if not ends_with_newline:
        text = text[: -len(newline)]

    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(text.encode("utf-8"))
    try:
        os.replace(tmp, path)
    except PermissionError as exc:
        tmp.unlink(missing_ok=True)
        raise DataError(
            f"Could not update {path.name}. Close it if it is open in another program."
        ) from exc


def comparable_failures(
    listing: dict[str, str],
    ticket: dict[str, str],
    *,
    allowed_statuses: tuple[str, ...] = ("available",),
) -> list[str]:
    """The comparable-home tests this listing fails for this ticket. Empty means it passes."""
    failures = []
    if not (
        listing["available_from"] <= ticket["check_in_date"]
        and listing["available_to"] >= ticket["check_out_date"]
    ):
        failures.append(
            f"dates: open {listing['available_from']} to {listing['available_to']}, "
            f"stay is {ticket['check_in_date']} to {ticket['check_out_date']}"
        )
    if int(listing["max_guests"]) < int(ticket["party_size"]):
        failures.append(
            f"guests: sleeps {listing['max_guests']}, party is {ticket['party_size']}"
        )
    if int(listing["bedrooms"]) < int(ticket["bedrooms"]):
        failures.append(
            f"bedrooms: has {listing['bedrooms']}, original had {ticket['bedrooms']}"
        )
    if listing["status"] not in allowed_statuses:
        failures.append(f"status: {listing['status']}")
    if Decimal(listing["nightly_price"]) > price_ceiling(ticket):
        failures.append(
            f"price: EUR {money(Decimal(listing['nightly_price']))} per night is above "
            f"the ceiling of EUR {money(price_ceiling(ticket))}"
        )
    return failures


def rating(listing: dict[str, str]) -> float | None:
    """New listings in the export have no rating yet."""
    text = listing.get("rating", "").strip()
    return float(text) if text else None


def listing_view(listing: dict[str, str], ticket: dict[str, str]) -> dict[str, Any]:
    price = Decimal(listing["nightly_price"])
    uplift_per_night = max(Decimal("0"), price - Decimal(ticket["nightly_price"]))
    return {
        "listing_id": listing["listing_id"],
        "title": listing["title"],
        "neighborhood": listing["neighborhood"],
        "bedrooms": int(listing["bedrooms"]),
        "max_guests": int(listing["max_guests"]),
        "nightly_price": money(price),
        "uplift_per_night": money(uplift_per_night),
        "uplift_total": money(uplift_per_night * nights(ticket)),
        "rating": rating(listing),
        "instant_book": listing["instant_book"] == "True",
        "host_id": listing["host_id"],
        "status": listing["status"],
    }
