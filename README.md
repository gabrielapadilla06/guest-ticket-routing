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

## Tool description

Each ticket type needs these tools:

- **safety**: `handoff_to_safety_agent`
- **refund**: `lookup_reservation`, `issue_refund`
- **rebooking**: `lookup_reservation`, `search_open_listings`, `hold_booking`, `message_host`

All six are built with FastMCP. `Lisbon Open Listings Export (16 Nov 2026).csv` is the Lisbon listings file: it contains every place where guests can rebook. `Lisbon Stranded Guest Tickets (16 Nov 2026).csv` contains the guests' tickets.

The tools work as follows:

- **`handoff_to_safety_agent`**: the call goes to a human, and the guest is kept in the loop with a check-in every 2 minutes.
- **`lookup_reservation`**: finds the reservation the guest made before, with its price, location and number of guests, in `Lisbon Stranded Guest Tickets (16 Nov 2026).csv`.
- **`issue_refund`**: decides whether a refund should be made, based on the information from `lookup_reservation` where needed. The guest's input must clearly state that they want a refund without giving another option, and must not include anything related to safety. The call goes to a human only if the AI is unsure about the guest's input. So if the guest mixes safety with a refund, or a rebooking with a refund, the call goes to a human: the AI proceeds with `handoff_to_safety_agent`, stating that it is unsure about the guest's input.
- **`search_open_listings`**: looks for open options in the Lisbon open listings export.
- **`hold_booking`**: changes the status of a potential booking in the Lisbon open listings export to `on_hold`.
- **`message_host`**: sends the host a message to book or to confirm availability, then books and changes the booking's status to `booked`.

## Booking tools

Each ticket type has its own MCP server (built with FastMCP), so each agent only sees its own tools:

| Ticket type | Server command | Tools |
|---|---|---|
| safety | `guest-safety-tools` | `handoff_to_safety_agent` |
| refund | `guest-refund-tools` | `lookup_reservation`, `issue_refund` |
| rebooking | `guest-rebooking-tools` | `lookup_reservation`, `search_open_listings`, `hold_booking`, `message_host` |

- **`handoff_to_safety_agent`** opens a case for a live Trust and Safety agent. It tells the guest that a person has their case, then checks in with the guest every 2 minutes until a human takes the case.
- **`lookup_reservation`** finds the guest's original reservation in the tickets file: price, total paid, neighbourhood, number of guests, bedrooms, dates and the 120% price ceiling.
- **`issue_refund`** is never used on a safety ticket before `handoff_to_safety_agent`. It has Claude read everything the guest wrote. It refunds only when the guest clearly asks for their money back, offers no other option and describes nothing related to safety. Anything unclear, including a guest who mixes safety or a rebooking with a refund, goes to a human through the safety hand-off. A refund is never more than `total_paid`.
- **`search_open_listings`** returns comparable homes from the open listings export: open for the whole stay, fits the party, enough bedrooms, `available`, and at most 120% of the original nightly price. The guest's preferred neighbourhoods come first.
- **`hold_booking`** is never used on a safety ticket before `handoff_to_safety_agent`. It sets a home's `status` to `on_hold` in the open listings file. A ticket holds one home at a time.
- **`message_host`** messages the host to confirm the held home, then sets its `status` to `booked`. There is no live host messaging system, so the host reply is simulated.

A human approves every refund, hold and booking before it happens. The MCP client asks the person at the keyboard. If nobody approves, nothing changes. Once a ticket is with a human, every refund, hold and booking on it is blocked.

### Data and state

- The tools read `Lisbon Stranded Guest Tickets (16 Nov 2026).csv` and read and update `Lisbon Open Listings Export (16 Nov 2026).csv` in the project folder. Only the `status` column of the listings file changes.
- Holds, bookings, refunds, hand-off cases and every message sent to guests and hosts are kept in `state/incident_state.json`.
- Environment variables override the defaults: `GTR_DATA_DIR`, `GTR_TICKETS_CSV`, `GTR_LISTINGS_CSV`, `GTR_STATE_DIR` and `GTR_CHECK_IN_SECONDS` (default `120`).

### Claude credentials

`issue_refund` calls Claude (`claude-opus-5-5`). Sign in once with `ant auth login`, or set `ANTHROPIC_API_KEY`. Without credentials, every refund goes to a human.

### Trust and Safety desk

```bash
guest-human-desk list                                   # open cases and their check-ins
guest-human-desk take HO-0001 --name "Ana Ribeiro"      # take a case: check-ins stop
guest-human-desk close HO-0001 --note "Guest is safe at a hotel."
```

### Using the servers in Claude Code

```bash
claude mcp add guest-safety -- .venv/Scripts/guest-safety-tools
claude mcp add guest-refund -- .venv/Scripts/guest-refund-tools
claude mcp add guest-rebooking -- .venv/Scripts/guest-rebooking-tools
```

On macOS or Linux the commands are in `.venv/bin/`.

## Tool description vs rules

`issue_refund` carries the most rules. This table compares its description in [tools.py](src/guest_ticket_routing/tools.py) with the rules in [spec.md](specs/001-ticket-handling-rules/spec.md):

| The description says | Rule in spec.md | Verdict |
|---|---|---|
| "Refund a refund ticket: a guest who asks for their money back instead of another home." | FR-006: a ticket is a refund if the guest asks for their money back instead of another home | Matches |
| "Never use this on a safety ticket before handoff_to_safety_agent: if the guest describes, or may describe, any of the five safety signals, a human gets the ticket first and decides any refund." | FR-003, FR-005 and FR-010 | Matches FR-003 and FR-005, which also treat doubt as safety. Weaker than FR-010 |
| "Anything unclear, including safety or a rebooking mixed with a refund, goes to a human instead." | FR-007 and FR-008 | Goes further than FR-008, and falls short of FR-007 |
| "A human approves every refund." | FR-009 | Matches. Without a human's yes, the tool refuses |
| "It is never more than the total paid, and it closes the stay." | Assumptions: refund amounts and the `total_paid` cap are out of scope | Goes further |

Gaps:

- **Weaker than FR-010.** FR-010 allows no booking tool on a safety ticket other than the hand-off, at any point. The description only rules out `issue_refund` before the hand-off. The tool also stops blocking once a human closes the case, which leaves Claude's reading of the message as the only check.
- **FR-007 and FR-008.** FR-008 says the AI *may* send an unsure ticket to a human, but the tool always does. It also has no exception for anger or a callback request, which FR-007 requires. Claude's reading counts "a call to talk through options" as another option, so a refund guest who asks for a call can end up with a human.
- **Rules the spec leaves out.** The `total_paid` cap and "one remedy per stay" come from the tool, not from spec.md.

## Setup

```bash
python -m venv .venv
source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
pytest
```

## Layout

```
src/guest_ticket_routing/
  tickets.py    the three ticket types
  servers.py    one FastMCP server per ticket type, and which tools each one gets
  tools.py      the six booking tools
  approval.py   asking a human to approve a refund, hold or booking
  intent.py     Claude reads the guest's message before any refund
  safety.py     hand-off cases and the 2-minute check-ins
  human.py      the Trust and Safety desk command
  data.py       reading the tickets, reading and updating the listings file
  state.py      holds, bookings, refunds, cases and messages
tests/          pytest tests, with small copies of the incident files in tests/fixtures/
```
