import asyncio

from fastmcp import Client

from conftest import TRIAGE, server_for
from guest_ticket_routing.tickets import TicketType

EXPECTED = {
    TRIAGE: {"lookup_reservation"},
    TicketType.REBOOKING: {
        "lookup_reservation",
        "search_open_listings",
        "hold_booking",
        "message_host",
    },
    TicketType.REFUND: {"issue_refund"},
    TicketType.SAFETY: {"handoff_to_safety_agent"},
}


async def _tools(agent):
    async with Client(server_for(agent)) as client:
        return {tool.name: tool.description for tool in await client.list_tools()}


def test_each_agent_sees_only_its_own_tools():
    for agent, expected in EXPECTED.items():
        assert set(asyncio.run(_tools(agent))) == expected


def test_all_six_tools_exist():
    assert len(set().union(*EXPECTED.values())) == 6


def test_refund_and_hold_say_never_before_the_safety_hand_off():
    descriptions = {}
    for agent in EXPECTED:
        descriptions.update(asyncio.run(_tools(agent)))
    assert len(descriptions) == 6 and all(descriptions.values())
    for name in ("issue_refund", "hold_booking"):
        assert (
            "Never use this on a safety ticket before handoff_to_safety_agent"
            in descriptions[name]
        )
