# Build prompts

The prompts given to the coding tool (Claude Code) to build the agent team, the triage run and the triage chat. Each prompt is kept word for word, typos included.

1. [The agent team and the triage run](#1-the-agent-team-and-the-triage-run)
2. [The triage chat](#2-the-triage-chat)
3. [The whole paste goes straight to agent 1](#3-the-whole-paste-goes-straight-to-agent-1)

## 1. The agent team and the triage run

This prompt was given on 22 Dec 2026 to build the four agents and the run over all 60 tickets: [agents.py](src/guest_ticket_routing/agents.py), [pipeline.py](src/guest_ticket_routing/pipeline.py), [openrouter.py](src/guest_ticket_routing/openrouter.py) and the changes to [servers.py](src/guest_ticket_routing/servers.py).

It builds on what already existed: the six tools from the earlier prompt in [README.md › Tool description](README.md#tool-description), and the rules in [specs/001-ticket-handling-rules/spec.md](specs/001-ticket-handling-rules/spec.md).

### Prompt

```text
implement the triage tool using the open router key that is in .env.local file. the model you should use is: qwen/qwen4-35b-a3b

use everything you alreaddy have built and change it in order to use the model from openrouter.

the file that holds the 60 tickets is : Lisbon Stranded Guest Tickets (16 Nov 2026).csv

these are the tools rach agetn will use:

agent 1: you wil look at the reservation from the user and determine guest_resquested and guest_message. if the message asks for a callback but there is no safety danger rule then determine what the user want by their message. if there is danger hidden in the message, then the guest_requested is not refund or rebooking but it hsould be a callback from a human agent. the tools you have available are : lookup reservation. based on the expected_outcome, you will handle the ticket to one of the following agents: agent 2 (rebooking), agent 3 (refund), agent 4(handoff to human agent), remember that before doing a refund you should handle to a human

agent 2: you are in charge of rebooking, you hace access to the following tools: lookup_reservation, search_open_listings, hold_booking, message_host

agent 3: you are in charge of refund, you have acces to issue_refund

agent4: you are in charge of keeping the user in the loop while waiting for a human agent to answer the call, for that, you will have to ask questions to the user while it's waiting, the user had rather a refund ask or a callback because of safety rules, the tools you have access to is: handoff_to safety agent. you should trigger this tool before keeping the human in the loop

the output of the process hsould be a json file reoirt saved in a folder called outut in the repo. with per ticket what the guest requested and message was, the expected outcome and the actual outcome were, and the solution process you took to solve it. then add a summary of the number of dangerous tickets were caught or missed an a list of the misses for the human agent to be able to review them
```

### Choices made while building that the prompt does not state

Running the prompt again may not lead to these choices, so they are listed here:

- **Agent 1 decides the outcome itself.** "Based on the expected_outcome" was read as one of the three outcomes, not the column. `expected_outcome` is only used to score the report, and no agent sees it.
- **No human approves during a run.** Every refund, hold and booking waits for a human. `guest-triage --approvals simulate` grants every approval, to show the whole process.
- **The run works on a copy of the listings file** and on its own state folder, so the real files never change.
- **Agent 1 hands the ticket on with `route_ticket`.** This tool changes nothing.
- **A ticket that may be dangerous always reaches a human.** If triage cannot decide, or agent 4 does not call `handoff_to_safety_agent`, the run hands the ticket over itself.
- **Requests only go to OpenRouter providers that keep no data** and that support every parameter sent.
- **The report is saved to `output/triage-report.json`** ("outut" in the prompt).

## 2. The triage chat

This prompt was given on 22 Dec 2026 to build the chat window: [chat.py](src/guest_ticket_routing/chat.py), [chat_page.html](src/guest_ticket_routing/chat_page.html), and the split of [pipeline.py](src/guest_ticket_routing/pipeline.py) into a triage step and a work step. It builds on the agent team from prompt 1.

### Prompt

```text
build a chat window for the triage of the tickets. it should works as follows: get the message from the user and save it as guest_message, ask for the guest_name, language

you should agent 1 that will tie the message from the guest to the triage job

each time each agent finishes its taks, the windows should show the outcome with details
it should return the reply, the tool calls and the outcome
```

### Choices made while building that the prompt does not state

- **The window is a web page served on this computer only** (`guest-triage-chat`, at http://127.0.0.1:8765), not a desktop app.
- **The guest's reservation is found by name,** or by reservation number when the name does not match exactly one reservation. The agents' tools need a reservation to work.
- **Each chat opens a new ticket** (`CHAT-0001`, …) that copies the reservation and uses the guest's own message. Its `guest_requested` is `other`, because the guest did not pick a request, and it has no `expected_outcome`.
- **Agent 1 runs first, then agent 2, 3 or 4.** The window shows one card per agent, then a final outcome card. For agent 1, the reply is its triage decision.
- **Like the triage run, the chat works on copies of the files,** and no human approves in the window.

## 3. The whole paste goes straight to agent 1

This prompt was given on 22 Dec 2026 to change the chat from prompt 2. The window no longer asks for the guest's name and language: the first send opens the ticket and starts agent 1. It changed [chat.py](src/guest_ticket_routing/chat.py), [chat_page.html](src/guest_ticket_routing/chat_page.html), the input agent 1 gets in [pipeline.py](src/guest_ticket_routing/pipeline.py), and how [data.py](src/guest_ticket_routing/data.py) and [tools.py](src/guest_ticket_routing/tools.py) handle a ticket with no reservation details.

### Prompt

```text
make the window pass the full pasted message, plus the things like LIS-TKT-0075 and RES-2026-10075, straight into Agent 1 on the first send.
```

### Choices made while building that the prompt does not state

- **Agent 1 gets the paste word for word,** except for `expected_outcome`, which is left out and only used to check agent 1's outcome at the end.
- **The ticket comes from the paste.** A CSV ticket row (with or without its header) or `field: value` lines become the ticket. A message that names a ticket or reservation from the incident file uses that reservation. Anything else becomes a ticket with only the message.
- **A ticket with no reservation details can still be triaged and handed to a human.** Agents 2 and 3 do not start on it, and the tools that refund, search, hold or book refuse it.
- **A ticket number already used in the window gets a new conversation,** such as `LIS-TKT-0001-2`, so earlier holds or hand-offs do not block it.
- **A paste with several tickets works only the first one.**
