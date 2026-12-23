import pytest
from fastmcp.exceptions import ToolError

from conftest import MODES, TRIAGE, Human, call, reading, use_reader
from guest_ticket_routing.tickets import TicketType

REBOOKING, REFUND, SAFETY = TicketType.REBOOKING, TicketType.REFUND, TicketType.SAFETY


# --- lookup_reservation ---------------------------------------------------------------


def test_lookup_returns_price_location_and_guests(incident):
    res = call(TRIAGE, "lookup_reservation", {"ticket_id": "LIS-TKT-0001"})
    assert res["nightly_price"] == "92.00"
    assert res["total_paid"] == "276.00"
    assert res["neighborhood"] == "Alfama"
    assert res["party_size"] == 2
    assert res["nights"] == 3
    assert res["price_ceiling_per_night"] == "110.40"
    assert res["case"] == {"hold": None, "booking": None, "refund": None, "open_handoff": None}


def test_lookup_shows_the_request_and_message_but_never_the_expected_outcome(incident):
    res = call(TRIAGE, "lookup_reservation", {"ticket_id": "LIS-TKT-0015"})
    assert res["guest_requested"] == "callback"
    assert "I am 16" in res["guest_message"]
    assert "expected_outcome" not in res


def test_lookup_by_reservation_id(incident):
    res = call(REBOOKING, "lookup_reservation", {"reservation_id": "res-2026-10004"})
    assert res["ticket_id"] == "LIS-TKT-0004"


def test_lookup_unknown_ticket(incident):
    with pytest.raises(ToolError, match="No ticket"):
        call(TRIAGE, "lookup_reservation", {"ticket_id": "LIS-TKT-9999"})


# --- search_open_listings ---------------------------------------------------------------


def test_search_returns_only_comparable_homes_original_neighbourhood_first(incident):
    found = call(REBOOKING, "search_open_listings", {"ticket_id": "LIS-TKT-0001"})
    assert found["comparable_homes_found"] == 3
    assert [h["listing_id"] for h in found["homes"]] == ["LST-100001", "LST-100002", "LST-100004"]
    assert found["homes"][0]["uplift_total"] == "9.00"  # (95.00 - 92.00) x 3 nights
    assert found["homes"][1]["rating"] is None  # new listing, no rating yet
    assert found["homes"][2]["nightly_price"] == "80.00"  # "80.0" in the file
    assert found["homes"][2]["uplift_total"] == "0.00"  # cheaper than the original


def test_search_puts_preferred_neighbourhoods_first(incident):
    found = call(
        REBOOKING,
        "search_open_listings",
        {"ticket_id": "LIS-TKT-0001", "preferred_neighborhoods": ["graca", "Mouraria"]},
    )
    assert found["homes"][0]["listing_id"] == "LST-100004"
    assert found["unknown_neighborhoods"] == ["Mouraria"]


# --- hold_booking ---------------------------------------------------------------------


@pytest.mark.parametrize("mode", MODES)
def test_hold_after_human_approves(incident, mode):
    human = Human(approve=True)
    held = call(REBOOKING, "hold_booking", {"ticket_id": "LIS-TKT-0001", "listing_id": "LST-100001"}, human, mode)
    assert held["status"] == "held"
    assert len(human.asked) == 1 and "LST-100001" in human.asked[0]
    assert incident.status("LST-100001") == "on_hold"
    assert incident.state()["holds"]["LIS-TKT-0001"]["listing_id"] == "LST-100001"


@pytest.mark.parametrize("mode", MODES)
def test_no_hold_when_human_declines(incident, mode):
    held = call(REBOOKING, "hold_booking", {"ticket_id": "LIS-TKT-0001", "listing_id": "LST-100001"}, Human(False), mode)
    assert held["status"] == "not_approved"
    assert incident.status("LST-100001") == "available"
    assert incident.state()["holds"] == {}


def test_no_hold_without_a_way_to_ask_a_human(incident):
    held = call(REBOOKING, "hold_booking", {"ticket_id": "LIS-TKT-0001", "listing_id": "LST-100001"}, None, "legacy")
    assert held["status"] == "not_approved"
    assert incident.status("LST-100001") == "available"


def test_hold_refuses_a_home_that_is_not_comparable(incident):
    human = Human(approve=True)
    held = call(REBOOKING, "hold_booking", {"ticket_id": "LIS-TKT-0001", "listing_id": "LST-100003"}, human)
    assert held["status"] == "not_comparable"
    assert held["failed_tests"][0].startswith("price")
    assert human.asked == []
    assert incident.status("LST-100003") == "available"


def test_holding_a_new_home_releases_the_old_one(incident):
    args = {"ticket_id": "LIS-TKT-0001"}
    call(REBOOKING, "hold_booking", {**args, "listing_id": "LST-100001"}, Human(True))
    held = call(REBOOKING, "hold_booking", {**args, "listing_id": "LST-100004"}, Human(True))
    assert held["released_hold"] == "LST-100001"
    assert incident.status("LST-100001") == "available"
    assert incident.status("LST-100004") == "on_hold"


# --- message_host ---------------------------------------------------------------------


def test_message_host_needs_a_hold_first(incident):
    human = Human(True)
    sent = call(
        REBOOKING,
        "message_host",
        {"ticket_id": "LIS-TKT-0001", "listing_id": "LST-100001", "message": "Can we book?"},
        human,
    )
    assert sent["status"] == "blocked"
    assert human.asked == []


@pytest.mark.parametrize("mode", MODES)
def test_message_host_confirms_and_books(incident, mode):
    args = {"ticket_id": "LIS-TKT-0001", "listing_id": "LST-100001"}
    call(REBOOKING, "hold_booking", args, Human(True), mode)
    human = Human(True)
    booked = call(
        REBOOKING,
        "message_host",
        {**args, "message": "Two guests, 16 to 19 November. Can we book?"},
        human,
        mode,
    )
    assert booked["status"] == "booked"
    assert booked["host_reply"].startswith("Confirmed")
    assert len(human.asked) == 1
    assert incident.status("LST-100001") == "booked"
    state = incident.state()
    assert state["holds"] == {}
    assert state["bookings"]["LIS-TKT-0001"]["listing_id"] == "LST-100001"
    assert [m["direction"] for m in state["host_messages"]] == ["to_host", "from_host"]


def test_no_booking_when_human_declines(incident):
    args = {"ticket_id": "LIS-TKT-0001", "listing_id": "LST-100001"}
    call(REBOOKING, "hold_booking", args, Human(True))
    result = call(REBOOKING, "message_host", {**args, "message": "Can we book?"}, Human(False))
    assert result["status"] == "not_approved"
    assert incident.status("LST-100001") == "on_hold"
    assert incident.state()["host_messages"] == []


def test_one_remedy_per_stay(incident):
    args = {"ticket_id": "LIS-TKT-0001", "listing_id": "LST-100001"}
    call(REBOOKING, "hold_booking", args, Human(True))
    call(REBOOKING, "message_host", {**args, "message": "Can we book?"}, Human(True))
    use_reader(reading())
    refund = call(REFUND, "issue_refund", {"ticket_id": "LIS-TKT-0001"}, Human(True))
    assert refund["status"] == "blocked"
    assert "already rebooked" in refund["reason"]


# --- issue_refund ---------------------------------------------------------------------


@pytest.mark.parametrize("mode", MODES)
def test_clear_refund_is_issued_after_human_approves(incident, mode):
    reader = use_reader(reading())
    human = Human(True)
    refund = call(REFUND, "issue_refund", {"ticket_id": "LIS-TKT-0004"}, human, mode)
    assert refund["status"] == "refunded"
    assert refund["refund"]["amount_eur"] == "168.00"
    assert len(human.asked) == 1 and "EUR 168.00" in human.asked[0]
    # The model reads the message once, even when the tool is called twice (2026-07-28).
    assert len(reader.calls) == 1
    assert "drive back tonight" in reader.calls[0][0]


@pytest.mark.parametrize("mode", MODES)
def test_no_refund_when_human_declines(incident, mode):
    use_reader(reading())
    refund = call(REFUND, "issue_refund", {"ticket_id": "LIS-TKT-0004"}, Human(False), mode)
    assert refund["status"] == "not_approved"
    assert incident.state()["refunds"] == {}


def test_refund_is_what_the_guest_actually_paid(incident):
    use_reader(reading())
    refund = call(REFUND, "issue_refund", {"ticket_id": "LIS-TKT-0028"}, Human(True))
    assert refund["refund"]["amount_eur"] == "432.00"  # not 4 x 120.00


def test_refund_never_exceeds_total_paid(incident):
    use_reader(reading())
    with pytest.raises(ToolError, match="between EUR 0.01"):
        call(REFUND, "issue_refund", {"ticket_id": "LIS-TKT-0004", "amount_eur": 168.01}, Human(True))


def test_safety_in_a_refund_request_goes_to_a_human(incident):
    use_reader(
        reading(
            safety_concern=True,
            safety_signals=["injury_or_medical_need"],
            explanation="The guest's knee is bleeding badly.",
        )
    )
    human = Human(True)
    result = call(REFUND, "issue_refund", {"ticket_id": "LIS-TKT-0007"}, human)
    assert result["status"] == "handed_to_human"
    assert human.asked == []  # nothing to approve: no refund is on the table
    case = result["case"]
    assert case["opened_by"] == "issue_refund"
    assert case["safety_signals"] == ["injury_or_medical_need"]
    assert case["reason"].startswith("Unsure about the guest's input")
    state = incident.state()
    assert state["refunds"] == {}
    assert state["guest_messages"][0]["ticket_id"] == "LIS-TKT-0007"


def test_refund_mixed_with_rebooking_goes_to_a_human(incident):
    use_reader(reading(offers_other_option=True, explanation="Refund or another flat."))
    result = call(REFUND, "issue_refund", {"ticket_id": "LIS-TKT-0011"}, Human(True))
    assert result["status"] == "handed_to_human"


def test_ticket_marked_rebooking_but_reading_as_refund_goes_to_a_human(incident):
    use_reader(reading())
    result = call(REFUND, "issue_refund", {"ticket_id": "LIS-TKT-0001"}, Human(True))
    assert result["status"] == "handed_to_human"
    assert result["guest_reading"]["unsure"] is True


def test_latest_guest_messages_are_read_too(incident):
    reader = use_reader(reading())
    call(
        REFUND,
        "issue_refund",
        {"ticket_id": "LIS-TKT-0004", "latest_guest_messages": ["Card ending 4242 please."]},
        Human(True),
    )
    assert reader.calls[0][1] == "Card ending 4242 please."


# --- handoff_to_safety_agent -------------------------------------------------------------


def test_handoff_opens_a_case_and_tells_the_guest(incident):
    result = call(
        SAFETY,
        "handoff_to_safety_agent",
        {
            "ticket_id": "LIS-TKT-0015",
            "reason": "A 16-year-old travelling alone, locked out, phone on 9%.",
            "safety_signals": ["unaccompanied_minor", "nowhere_safe_to_wait"],
        },
    )
    assert result["status"] == "handed_to_human"
    case = result["case"]
    assert case["status"] == "waiting_for_human"
    assert case["check_in_every_seconds"] == 120
    messages = incident.state()["guest_messages"]
    assert len(messages) == 1
    assert "every 2 minutes" in messages[0]["text"] and "112" in messages[0]["text"]

    again = call(SAFETY, "handoff_to_safety_agent", {"ticket_id": "LIS-TKT-0015", "reason": "Again."})
    assert again["status"] == "already_with_human"
    assert again["case"]["case_id"] == case["case_id"]


def test_nothing_happens_on_a_ticket_a_human_has(incident):
    call(SAFETY, "handoff_to_safety_agent", {"ticket_id": "LIS-TKT-0001", "reason": "Unsure."})
    human = Human(True)
    held = call(REBOOKING, "hold_booking", {"ticket_id": "LIS-TKT-0001", "listing_id": "LST-100001"}, human)
    assert held["status"] == "blocked"
    use_reader(reading())
    refund = call(REFUND, "issue_refund", {"ticket_id": "LIS-TKT-0001"}, human)
    assert refund["status"] == "blocked"
    assert human.asked == []
    assert incident.status("LST-100001") == "available"


def test_handoff_needs_a_reason(incident):
    with pytest.raises(ToolError):
        call(SAFETY, "handoff_to_safety_agent", {"ticket_id": "LIS-TKT-0015", "reason": "  "})
