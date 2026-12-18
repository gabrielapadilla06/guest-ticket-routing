import asyncio

from fastmcp import Client

from guest_ticket_routing.servers import build_server
from guest_ticket_routing.tickets import TicketType

EXPECTED = {
    TicketType.SAFETY: {"handoff_to_safety_agent"},
    TicketType.REFUND: {"lookup_reservation", "issue_refund"},
    TicketType.REBOOKING: {
        "lookup_reservation",
        "search_open_listings",
        "hold_booking",
        "message_host",
    },
}


async def _tool_names(ticket_type):
    async with Client(build_server(ticket_type)) as client:
        return {tool.name for tool in await client.list_tools()}


def test_each_agent_sees_only_its_own_tools():
    for ticket_type, expected in EXPECTED.items():
        assert asyncio.run(_tool_names(ticket_type)) == expected


def test_all_six_tools_exist():
    assert len(set().union(*EXPECTED.values())) == 6


async def _descriptions():
    found = {}
    for ticket_type in EXPECTED:
        async with Client(build_server(ticket_type)) as client:
            found.update({tool.name: tool.description for tool in await client.list_tools()})
    return found


def test_refund_and_hold_say_never_before_the_safety_hand_off():
    descriptions = asyncio.run(_descriptions())
    assert len(descriptions) == 6 and all(descriptions.values())
    for name in ("issue_refund", "hold_booking"):
        assert (
            "Never use this on a safety ticket before handoff_to_safety_agent"
            in descriptions[name]
        )
