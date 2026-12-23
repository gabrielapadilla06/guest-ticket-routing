from __future__ import annotations

import asyncio
import shutil
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastmcp import Client

from guest_ticket_routing import intent
from guest_ticket_routing.data import load_listings
from guest_ticket_routing.intent import RefundIntent
from guest_ticket_routing.servers import build_server, build_triage_server
from guest_ticket_routing.state import StateStore
from guest_ticket_routing.tickets import TicketType

FIXTURES = Path(__file__).parent / "fixtures"

# Both MCP protocol eras: "legacy" asks the human inside the call,
# "auto" negotiates 2026-07-28, where the tool asks and is called again.
MODES = ["legacy", "auto"]


@pytest.fixture
def incident(tmp_path, monkeypatch):
    tickets = tmp_path / "tickets.csv"
    listings = tmp_path / "listings.csv"
    shutil.copy(FIXTURES / "tickets.csv", tickets)
    shutil.copy(FIXTURES / "listings.csv", listings)
    state_dir = tmp_path / "state"
    monkeypatch.setenv("GTR_TICKETS_CSV", str(tickets))
    monkeypatch.setenv("GTR_LISTINGS_CSV", str(listings))
    monkeypatch.setenv("GTR_STATE_DIR", str(state_dir))
    monkeypatch.setenv("GTR_CHECK_IN_SECONDS", "120")
    yield SimpleNamespace(
        tickets=tickets,
        listings=listings,
        state_dir=state_dir,
        status=lambda listing_id: {
            row["listing_id"]: row["status"] for row in load_listings(listings)
        }[listing_id],
        state=lambda: StateStore(state_dir).read(),
    )
    intent.set_reader(None)


class Human:
    """Stands in for the person at the MCP client who approves or declines."""

    def __init__(self, approve: bool) -> None:
        self.approve = approve
        self.asked: list[str] = []

    async def __call__(self, message, response_type, params, context):
        self.asked.append(message)
        return response_type(value=self.approve)


class FakeReader:
    def __init__(self, reading: RefundIntent) -> None:
        self.reading = reading
        self.calls: list[list[str]] = []

    async def read(self, guest_messages: list[str]) -> RefundIntent:
        self.calls.append(guest_messages)
        return self.reading


def reading(**overrides: Any) -> RefundIntent:
    values = dict(
        asks_for_refund=True,
        offers_other_option=False,
        safety_concern=False,
        safety_signals=[],
        unsure=False,
        explanation="The guest asks only for their money back.",
    )
    values.update(overrides)
    return RefundIntent(**values)


def use_reader(result: RefundIntent) -> FakeReader:
    reader = FakeReader(result)
    intent.set_reader(reader)
    return reader


TRIAGE = "triage"


def server_for(ticket_type):
    return build_triage_server() if ticket_type == TRIAGE else build_server(ticket_type)


async def _call(ticket_type, tool, args, human, mode):
    async with Client(server_for(ticket_type), elicitation_handler=human, mode=mode) as client:
        result = await client.call_tool(tool, args)
        return result.structured_content


def call(ticket_type: TicketType | str, tool: str, args: dict, human: Human | None = None, mode: str = "auto"):
    return asyncio.run(_call(ticket_type, tool, args, human, mode))
