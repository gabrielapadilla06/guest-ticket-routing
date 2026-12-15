from guest_ticket_routing import TicketType


def test_ticket_types():
    assert {t.value for t in TicketType} == {"rebooking", "refund", "safety"}
