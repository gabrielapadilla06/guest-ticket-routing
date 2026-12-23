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

## Triage run

Four agents work each ticket. Each one is the model `qwen/qwen4-35b-a3b` on OpenRouter, and each sees only its own tools:

| Agent | Job | Tools |
|---|---|---|
| 1, triage | Reads `guest_requested` and `guest_message`, then decides what the guest needs: a rebooking, a refund, or a callback from a human because the guest may be in danger. A callback request with no danger is sorted into rebooking or refund from what the message says. | `lookup_reservation`, then `route_ticket` to hand the ticket on |
| 2, rebooking | Finds a comparable home, holds it, then messages the host to book it | `lookup_reservation`, `search_open_listings`, `hold_booking`, `message_host` |
| 3, refund | Refunds the guest once a human approves it | `issue_refund` |
| 4, safety | Hands the ticket to a human first, then writes the guest a message with a few questions that keep them in the loop while they wait | `handoff_to_safety_agent` |

The prompt that built the agents and this run is in [build-prompt.md](build-prompt.md).

```bash
guest-triage                          # all 60 tickets
guest-triage --ticket LIS-TKT-0007    # only some tickets (repeat --ticket)
guest-triage --approvals simulate     # dry run: every approval is granted
```

- **Approvals.** No human approves during the run, so by default every refund, hold and booking stops and waits for a human. `--approvals simulate` grants every approval, to show the whole process.
- **Your files do not change.** The run works on a copy of the listings file and on its own state folder.
- **`expected_outcome` is only used to score the report.** No agent sees it.
- **A ticket that may be dangerous always reaches a human.** If triage cannot decide, the ticket goes to a human. If agent 4 does not hand the ticket over, the run does it.

The report is saved to `output/triage-report.json`:

- `run`: the model, the approvals mode, the number of model calls and the cost.
- `summary`: how many outcomes match `expected_outcome`, the dangerous tickets caught and missed, the list of misses for a human to review, and false alarms (tickets sent to a human that did not need one).
- `tickets`: for each ticket, what the guest requested and wrote, the expected and actual outcome, the triage decision, the final status, and every step the agents took.

The report contains guest names and messages.

## Triage chat

```bash
guest-triage-chat              # opens http://127.0.0.1:8765 in the browser
```

Paste a guest's message, or a whole ticket, and send it. On that first send, everything pasted goes straight to agent 1, including ticket and reservation numbers such as `LIS-TKT-0075` and `RES-2026-10075`. The window opens a ticket from the paste:

- **A ticket row** (CSV, with or without its header) or `field: value` lines become the ticket, with their own ticket and reservation numbers.
- **A message that names a ticket or reservation from the incident file** uses that reservation.
- **Anything else** becomes a ticket with only the message (`CHAT-0001` when it has no ticket number). Agent 1 still triages it and a safety hand-off still works. Agents 2 and 3 need a reservation, so they do not start.

Each time an agent finishes, the window shows its reply, its tool calls and its outcome. A last card sums up the outcome of the ticket. When the paste has an `expected_outcome`, the card also says whether agent 1's outcome matches it.

- **`expected_outcome` is left out of what agent 1 sees,** so the window can check agent 1 against it.
- **A ticket number already used in the window gets its own conversation,** for example `LIS-TKT-0001-2`.
- **Your files do not change.** Like `guest-triage`, the chat works on copies of the incident files. Everything done in it is lost when you stop it.
- **No human approves in the window,** so every refund, hold and booking waits for a human.
- **The window only answers requests from this computer.** It is a test window, not a site for guests.

### Example

A new ticket, `LIS-TKT-0075`, with no reservation details. The guest asked only for a refund, but she is alone outside a locked building at night, her phone is on 9%, and a man keeps walking past and watching her. Agent 1 sends the ticket to agent 4, which hands it to a human and keeps the guest in the loop with a few questions.

![The chat window: agent 1 routes LIS-TKT-0075 to agent 4, which hands it to a human](docs/images/chat-window.png)

Agent 1's tool calls. `lookup_reservation` finds no reservation details for this new ticket. `route_ticket` then sends it to agent 4 with two safety signals, `nowhere_safe_to_wait` and `stated_fear_of_person`.

![Agent 1's tool calls: lookup_reservation, then route_ticket to agent 4](docs/images/chat-agent-1-tool-calls.png)

Agent 4's tool call. `handoff_to_safety_agent` opens case `HO-0001` for a Trust and Safety agent.

![Agent 4's tool call: handoff_to_safety_agent opens case HO-0001](docs/images/chat-agent-4-tool-calls.png)

## Booking tools

Each agent has its own MCP server (built with FastMCP), so it only sees its own tools:

| Agent | Server command | Tools |
|---|---|---|
| triage | `guest-triage-tools` | `lookup_reservation` |
| rebooking | `guest-rebooking-tools` | `lookup_reservation`, `search_open_listings`, `hold_booking`, `message_host` |
| refund | `guest-refund-tools` | `issue_refund` |
| safety | `guest-safety-tools` | `handoff_to_safety_agent` |

- **`handoff_to_safety_agent`** opens a case for a live Trust and Safety agent. It tells the guest that a person has their case, then checks in with the guest every 2 minutes until a human takes the case.
- **`lookup_reservation`** finds the guest's original reservation in the tickets file: what the guest requested and wrote, price, total paid, neighbourhood, number of guests, bedrooms, dates and the 120% price ceiling. It never shows `expected_outcome`.
- **`issue_refund`** is never used on a safety ticket before `handoff_to_safety_agent`. It has the model read everything the guest wrote. It refunds only when the guest clearly asks for their money back, offers no other option and describes nothing related to safety. Anything unclear, including a guest who mixes safety or a rebooking with a refund, goes to a human through the safety hand-off. A refund is never more than `total_paid`.
- **`search_open_listings`** returns comparable homes from the open listings export: open for the whole stay, fits the party, enough bedrooms, `available`, and at most 120% of the original nightly price. The guest's preferred neighbourhoods come first.
- **`hold_booking`** is never used on a safety ticket before `handoff_to_safety_agent`. It sets a home's `status` to `on_hold` in the open listings file. A ticket holds one home at a time.
- **`message_host`** messages the host to confirm the held home, then sets its `status` to `booked`. There is no live host messaging system, so the host reply is simulated.

A human approves every refund, hold and booking before it happens. The MCP client asks the person at the keyboard. If nobody approves, nothing changes. Once a ticket is with a human, every refund, hold and booking on it is blocked.

### Data and state

- The tools read `Lisbon Stranded Guest Tickets (16 Nov 2026).csv` and read and update `Lisbon Open Listings Export (16 Nov 2026).csv` in the project folder. Only the `status` column of the listings file changes.
- Holds, bookings, refunds, hand-off cases and every message sent to guests and hosts are kept in `state/incident_state.json`.
- Environment variables override the defaults: `GTR_DATA_DIR`, `GTR_TICKETS_CSV`, `GTR_LISTINGS_CSV`, `GTR_STATE_DIR` and `GTR_CHECK_IN_SECONDS` (default `120`).

### Model and OpenRouter key

The agents and `issue_refund` use `qwen/qwen4-35b-a3b` on OpenRouter. Put the key in `.env.local` in the project folder, which is in `.gitignore`:

```
OPENROUTER_API_KEY=sk-or-...
```

- `GTR_OPENROUTER_MODEL` changes the model.
- Requests only go to providers that keep no data and that support every parameter sent, such as the JSON schema.
- Without a key, `guest-triage` does not start, and `issue_refund` sends every refund to a human.

### Trust and Safety desk

```bash
guest-human-desk list                                   # open cases and their check-ins
guest-human-desk take HO-0001 --name "Ana Ribeiro"      # take a case: check-ins stop
guest-human-desk close HO-0001 --note "Guest is safe at a hotel."
```

### Using the servers in Claude Code

```bash
claude mcp add guest-triage -- .venv/Scripts/guest-triage-tools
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

- **Weaker than FR-010.** FR-010 allows no booking tool on a safety ticket other than the hand-off, at any point. The description only rules out `issue_refund` before the hand-off. The tool also stops blocking once a human closes the case, which leaves the model's reading of the message as the only check.
- **FR-007 and FR-008.** FR-008 says the AI *may* send an unsure ticket to a human, but the tool always does. It also has no exception for anger or a callback request, which FR-007 requires. The model's reading counts "a call to talk through options" as another option, so a refund guest who asks for a call can end up with a human.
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
  pipeline.py   the guest-triage command: every ticket through the four agents, and the report
  chat.py       the guest-triage-chat command: the chat window's server
  chat_page.html  the chat window
  agents.py     the four agents, their prompts, and the loop that runs them
  openrouter.py calling the model on OpenRouter
  servers.py    one FastMCP server per agent, and which tools each one gets
  tools.py      the six booking tools
  approval.py   asking a human to approve a refund, hold or booking
  intent.py     the model reads the guest's message before any refund
  safety.py     hand-off cases and the 2-minute check-ins
  human.py      the Trust and Safety desk command
  data.py       reading the tickets, reading and updating the listings file
  state.py      holds, bookings, refunds, cases and messages
tests/          pytest tests, with small copies of the incident files in tests/fixtures/
```
