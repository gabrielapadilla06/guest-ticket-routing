import asyncio

from fastmcp import Client

from guest_ticket_routing import human, safety
from guest_ticket_routing.servers import build_server
from guest_ticket_routing.tickets import TicketType


def _check_ins(incident):
    return [m for m in incident.state()["guest_messages"] if m["text"].startswith("Check-in")]


def test_guest_is_checked_in_on_until_a_human_takes_the_case(incident, monkeypatch, capsys):
    monkeypatch.setenv("GTR_CHECK_IN_SECONDS", "0.2")

    async def scenario():
        async with Client(build_server(TicketType.SAFETY)) as client:
            await client.call_tool(
                "handoff_to_safety_agent",
                {"ticket_id": "LIS-TKT-0015", "reason": "Minor alone.", "safety_signals": ["unaccompanied_minor"]},
            )
            await asyncio.sleep(0.9)
            sent_while_waiting = len(_check_ins(incident))

            assert human.main(["take", "HO-0001", "--name", "Ana"]) == 0
            await asyncio.sleep(0.6)
            return sent_while_waiting, len(_check_ins(incident))

    while_waiting, after_taken = asyncio.run(scenario())
    assert while_waiting >= 2
    assert after_taken == while_waiting  # no check-ins once a human has the case
    last = incident.state()["guest_messages"][-1]["text"]
    assert last.startswith("Ana from our Trust and Safety team has your case now")


def test_check_ins_are_due_every_interval(incident, monkeypatch):
    monkeypatch.setenv("GTR_CHECK_IN_SECONDS", "120")
    ticket = {"ticket_id": "LIS-TKT-0007", "reservation_id": "RES-2026-10007", "guest_name": "Chloe"}
    safety.open_handoff(ticket, "Injured.", ["injury_or_medical_need"], opened_by="test")
    assert safety.send_due_check_ins() == 0  # the first one is 2 minutes away


def test_human_desk_lists_and_closes_cases(incident, capsys):
    ticket = {"ticket_id": "LIS-TKT-0007", "reservation_id": "RES-2026-10007", "guest_name": "Chloe"}
    safety.open_handoff(ticket, "Injured.", ["injury_or_medical_need"], opened_by="test")
    assert human.main(["list"]) == 0
    assert "HO-0001" in capsys.readouterr().out
    assert human.main(["close", "HO-0001", "--note", "Guest at a clinic."]) == 0
    assert human.main(["list"]) == 0
    assert "No open cases." in capsys.readouterr().out
    assert human.main(["take", "HO-9999", "--name", "Ana"]) == 1
