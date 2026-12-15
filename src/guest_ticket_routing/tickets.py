"""Ticket types for the stranded guest support agent team."""

from enum import Enum


class TicketType(str, Enum):
    """Each ticket type is handled by its own agent with its own booking tools."""

    REBOOKING = "rebooking"
    REFUND = "refund"
    SAFETY = "safety"
