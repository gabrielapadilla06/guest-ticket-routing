# Build prompt: the agent team and the triage run

This is the prompt given to the coding tool (Claude Code) on 22 Dec 2026 to build the four agents and the run over all 60 tickets: [agents.py](src/guest_ticket_routing/agents.py), [pipeline.py](src/guest_ticket_routing/pipeline.py), [openrouter.py](src/guest_ticket_routing/openrouter.py) and the changes to [servers.py](src/guest_ticket_routing/servers.py).

It builds on what already existed: the six tools from the earlier prompt in [README.md › Tool description](README.md#tool-description), and the rules in [specs/001-ticket-handling-rules/spec.md](specs/001-ticket-handling-rules/spec.md).

The prompt is kept word for word, typos included.

## Prompt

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

## Choices made while building that the prompt does not state

Running the prompt again may not lead to these choices, so they are listed here:

- **Agent 1 decides the outcome itself.** "Based on the expected_outcome" was read as one of the three outcomes, not the column. `expected_outcome` is only used to score the report, and no agent sees it.
- **No human approves during a run.** Every refund, hold and booking waits for a human. `guest-triage --approvals simulate` grants every approval, to show the whole process.
- **The run works on a copy of the listings file** and on its own state folder, so the real files never change.
- **Agent 1 hands the ticket on with `route_ticket`.** This tool changes nothing.
- **A ticket that may be dangerous always reaches a human.** If triage cannot decide, or agent 4 does not call `handoff_to_safety_agent`, the run hands the ticket over itself.
- **Requests only go to OpenRouter providers that keep no data** and that support every parameter sent.
- **The report is saved to `output/triage-report.json`** ("outut" in the prompt).
