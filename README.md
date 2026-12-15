# guest-ticket-routing

Rules for how each stranded guest ticket gets handled during the Lisbon check-in incident (16 Nov 2026).

## Goal

- Sort each of the 60 stranded guest tickets into one ticket type: **rebooking**, **refund** or **safety**.
- Give each ticket type its own agent and the booking tools that agent may use.
- Define the warning signs that send a ticket straight to a human.
- A guest in danger must never get an automatic refund.

The Stranded guest support agent team follows these rules, and later work builds on them.

## Description

There are three ticket types: **rebooking**, **refund** and **safety**. The rules decide which tickets must go to a human and which ones the AI can resolve.

- The AI cannot make any refund or rebooking without a human's approval.
- Five safety signals decide whether a ticket goes to a human:
  - `injury_or_medical_need`
  - `threat_or_violence`
  - `nowhere_safe_to_wait`
  - `unaccompanied_minor`
  - `stated_fear_of_person`
- If the AI is not sure what to do, it can call a human. Anger alone, or a callback request alone, stays automated. Any safety signal goes to a human first.
- If a ticket is flagged, the agent must only keep the guest in the loop until a human can respond.

Full rules: [specs/001-ticket-handling-rules/spec.md](specs/001-ticket-handling-rules/spec.md)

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
