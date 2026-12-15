# guest-ticket-routing

Rules for how each stranded guest ticket gets handled during the Lisbon check-in incident (16 Nov 2026).

## Goal

- Sort each of the 60 stranded guest tickets into one ticket type: **rebooking**, **refund** or **safety**.
- Give each ticket type its own agent and the booking tools that agent may use.
- Define the warning signs that send a ticket straight to a human.
- A guest in danger must never get an automatic refund.

The Stranded guest support agent team follows these rules, and later work builds on them.

## Setup

```bash
python -m venv .venv
source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
pytest
```

## Layout

```
src/guest_ticket_routing/   package code
tests/                      pytest tests
```
