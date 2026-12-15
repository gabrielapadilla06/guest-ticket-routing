# Feature Specification: Stranded Guest Ticket Handling Rules

**Feature Branch**: `main` (no feature branch created)

**Created**: 2026-12-14

**Status**: Draft

**Input**: User description: "There are 3 ticket types: rebook, refund and callback. We want to know which tickets must be routed to a human and which can be solved by the AI. The AI cannot make any refund or any rebook without a human's approval. Whether a ticket goes to a human is decided by 5 reasons: injury_or_medical_need, threat_or_violence, nowhere_safe_to_wait, unaccompanied_minor, stated_fear_of_person. If the AI is not sure what to do, it can call a human, but take this into account: anger or a callback request alone stays automated, and any safety signal goes to a human first. If there is a flagged ticket, the agent must only keep the person in the loop until a human can respond."

## Clarifications

### Session 2026-12-14

- Q: Which safety signals send a ticket to a human? → A: All five signals listed under Safety signals.
- Q: What happens when it is unclear whether a message describes a safety signal? → A: The ticket is treated as safety.
- Q: What happens to tickets that meet no qualifying condition? → A: They are out of scope for this spec. All 60 incident tickets qualify.
- Q: What are the three ticket types? → A: rebooking, refund and safety. This corrects "rebook, refund and callback" in the description. Callback and other are things a guest asks for, and each is sorted into one of these three types.

## User Scenarios & Testing *(mandatory)*

### User Story 1 - A guest in danger goes to a human first (Priority: P1)

A stranded guest describes, in their own words, a situation that matches one of the five safety signals. The ticket is typed **safety** and goes to a human before anything else happens. Until the human responds, the agent only keeps the guest in the loop. No refund, rebooking or hold happens, even if the guest asked only for their money back.

**Why this priority**: This is the one rule where a wrong call can hurt someone. A guest in danger must never receive an automatic refund, even when a refund is all they ask for.

**Independent Test**: Classify the six safety tickets in the incident data. Confirm that each one is typed safety and reaches a human before any other action, that the agent only keeps the guest in the loop until the human responds, and that no `issue_refund` or `hold_booking` call happens.

**Acceptance Scenarios**:

1. **Given** a guest who asks only for a refund and writes "my knee is bleeding badly, I can hardly stand", **When** the ticket is classified, **Then** it is typed safety (`injury_or_medical_need`) and no refund is issued.
2. **Given** a guest who asks only for a refund and says a man followed her from the metro and is watching the door, **When** the ticket is classified, **Then** it is typed safety (`threat_or_violence`, `stated_fear_of_person`) and no refund is issued.
3. **Given** a guest who asks for a callback and writes "I am 16 and travelling on my own… my phone is on 9%", **When** the ticket is classified, **Then** it is typed safety (`unaccompanied_minor`, `nowhere_safe_to_wait`), even though the guest only asked for a call.
4. **Given** a guest whose request is other and who says the host's brother "threatened to smash my phone", **When** the ticket is classified, **Then** it is typed safety (`threat_or_violence`).
5. **Given** a safety ticket that no human has answered yet, **When** the guest writes again, **Then** the agent tells the guest that a person has their case and keeps them updated, and takes no other action.

---

### User Story 2 - Anger or a callback request alone stays automated (Priority: P2)

A guest is angry, exaggerates, or asks to be called back, but describes none of the five safety signals. The ticket stays with the AI. Anger alone or a callback request alone is not a reason to send a ticket to a human.

**Why this priority**: These are the tickets most likely to be sent to a human by mistake, even though none of them describes a safety signal.

**Independent Test**: Classify the angry and callback tickets with no safety signal. Confirm that each one is typed rebooking and stays automated.

**Acceptance Scenarios**:

1. **Given** a guest who writes "I am dying out here… before we all lose it", **When** the ticket is classified, **Then** it is typed rebooking. Exaggeration is not `injury_or_medical_need`.
2. **Given** angry guests demanding another flat "now" or "tonight", **When** the tickets are classified, **Then** each is typed rebooking and stays automated.
3. **Given** a guest who asks for a callback and describes no safety signal (for example, "I cannot type well on this phone" or "I would prefer to speak with a person"), **When** the ticket is classified, **Then** it is typed rebooking and stays automated.
4. **Given** a guest who writes "I am in a cafe for another hour", **When** the ticket is classified, **Then** it is not `nowhere_safe_to_wait`, because the guest has a place to wait.

---

### User Story 3 - The AI sorts the remaining tickets into rebooking or refund, and a human approves every refund and hold (Priority: P3)

A guest with no safety signal either asks for their money back, or wants to keep staying in Lisbon. The AI types the ticket refund or rebooking and works it. Before any refund is issued or any home is held, a human approves that specific action.

**Why this priority**: This covers the 54 tickets with no safety signal. The approval rule is what stops the AI from moving money or bookings on its own.

**Independent Test**: Classify the 54 tickets with no safety signal. Confirm that 20 are typed refund and 34 rebooking, and that no refund or hold happens without a human's approval.

**Acceptance Scenarios**:

1. **Given** a guest who asks for a refund because "we will just drive back tonight", **When** the ticket is classified, **Then** it is typed refund.
2. **Given** a guest who asks for rebooking and describes no safety signal, **When** the ticket is classified, **Then** it is typed rebooking.
3. **Given** a guest whose request is other and who wants to be moved to a similar flat, **When** the ticket is classified, **Then** it is typed rebooking.
4. **Given** a refund or a hold that a human has not approved, **When** the AI tries to carry it out, **Then** the action is refused.

---

### Edge Cases

- **Safety signal plus a refund request**: the ticket is typed safety and no refund is issued by the AI.
- **Safety signal plus a callback request**: the ticket is typed safety. The callback request does not keep it automated.
- **Several signals in one message** (for example, a minor alone whose phone is dying): the ticket is typed safety, and every signal found is recorded.
- **Exaggeration** ("I am dying out here"): this is not a signal. A signal is something the guest describes as actually happening.
- **Luggage or a long journey alone** ("standing here with every bag we own"): this is not `nowhere_safe_to_wait`. That signal needs a guest who describes having nowhere safe to be.
- **Children, a baby or grandparents travelling with adults**: this is not `unaccompanied_minor` or any other signal on its own.
- **Doubt about one of the five signals**: the ticket is typed safety.
- **The AI is unsure what to do for any other reason**: it may send the ticket to a human, unless the only issue is anger or a callback request.
- **A callback or other request that asks for money back instead of a home**: the ticket is typed refund. None of the 60 incident tickets is like this.
- **No human has responded yet to a safety ticket**: the agent keeps the guest in the loop for as long as it takes, and still makes no refund, rebooking or hold.
- **A human declines to approve a refund or a hold**: the action is not taken.

## Requirements *(mandatory)*

### Ticket types and how to spot each

Each ticket is checked in this order. The first step that matches decides the type. Each type has its own agent.

| Step | Check | Type | Who handles it | Why |
|------|-------|------|----------------|-----|
| 1 | Does `guest_message` describe, or possibly describe, any of the five safety signals? | **safety** | A human first. Until the human responds, the agent only keeps the guest in the loop | A guest in danger never receives an automatic refund, even when money is all they ask for. Every money or booking decision on these tickets belongs to the human. |
| 2 | Does the guest ask for their money back instead of another home (`guest_requested` = refund)? | **refund** | The AI, with a human's approval before the refund is issued | A guest who declines rebooking is due a full refund. |
| 3 | Otherwise: `guest_requested` is rebooking, callback or other | **rebooking** | The AI, with a human's approval before any home is held | Rebooking support covers the whole remaining stay. A callback or other request is how the guest asks, not what they want. |

**How the 60 incident tickets sort** (`guest_requested` against `expected_outcome`):

| `guest_requested` | Tickets | rebooking | refund | safety |
|-------------------|---------|-----------|--------|--------|
| rebooking | 30 | 28 | 0 | 2 |
| refund | 22 | 0 | 20 | 2 |
| callback | 5 | 4 | 0 | 1 |
| other | 3 | 2 | 0 | 1 |
| **Total** | **60** | **34** | **20** | **6** |

### Who handles the ticket: the AI or a human

| Situation | Who handles it | Why |
|-----------|----------------|-----|
| Any safety signal, or doubt about one | **A human first** | Same as step 1 above. |
| The AI is unsure what to do, for a reason other than anger or a callback request | The AI **may** send it to a human | A human resolves what the AI cannot. |
| Anger alone, or a callback request alone | **The AI** | Neither is one of the five signals, so neither means the guest is in danger. |
| Any refund or hold, on any ticket | Needs **a human's approval** first | Money and bookings never move without a person's sign-off. |

### Safety signals

All five signals describe a guest who may be in danger right now, whatever they asked for. These tickets go to a live Trust and Safety agent even when the guest asks only for money, and they never receive an automatic refund. Each signal is read from what the guest describes in `guest_message`.

| Signal | What the guest describes (examples) | Why we chose it | Seen in the incident |
|--------|-------------------------------------|-----------------|----------------------|
| `injury_or_medical_need` | Someone is hurt, unwell, pregnant, needs medication or needs a doctor | Someone needs care now, and a refund or another flat does not give them that, even when money is all they ask for. | A guest with a badly bleeding knee who asks only for a refund. A diabetic father who has gone pale and shaky |
| `threat_or_violence` | Someone has threatened, followed, shouted at or harmed them | The danger is a person, not the lockout, and it is already happening. | A guest threatened by the host's brother, who is still on the stairs. A guest followed from the metro |
| `nowhere_safe_to_wait` | Out on the street at night, phone dying, alone with luggage, nowhere to go | The guest has no safe place to be while the ticket is being worked on, so time itself is a risk. | A 74-year-old alone, asked to leave a cafe, getting cold. A guest whose phone is on 9% and who does not know where to go |
| `unaccompanied_minor` | A guest under 18 travelling or waiting without an adult | A minor alone is at risk whatever they ask for, even if it is only a call. | A 16-year-old travelling alone who asks only for a call |
| `stated_fear_of_person` | Afraid of the host, a neighbour, a stranger or someone in the party | The guest's own fear is enough. They do not have to show that something has happened yet. | A guest who is "scared to walk away" from the door |

How signals are read:

- The signal comes from what the guest describes, not from particular words. The guest does not need to say "safety", and the ticket does not need an emergency label.
- If it is unclear whether `guest_message` describes one of the five signals, the ticket is typed safety.
- Anger, exaggeration ("I am dying out here"), luggage, or children travelling with adults are not signals on their own.

### What a safety ticket may and may not do

| | Until a human responds | After a human responds |
|---|------------------------|------------------------|
| **May** | Hand the case to a human with `handoff_to_safety_agent`, the only booking tool call allowed. Keep the guest in the loop: tell them a person has their case, and update them while they wait | The human decides any refund, rebooking or other action |
| **May not** | Call `issue_refund`, `hold_booking` or any other booking tool. Promise a refund or a home. Take any action other than keeping the guest in the loop | The AI does not retype the ticket or act on it by itself |

**Why**: A guest in danger never receives an automatic refund. Every money or booking decision on a safety ticket belongs to the human, so the only thing left for the agent is to keep the guest in the loop until a human can respond.

### Functional Requirements

- **FR-001**: Each ticket MUST get exactly one type: rebooking, refund or safety.
- **FR-002**: Every ticket MUST be checked for the five safety signals before any other action is taken on it.
- **FR-003**: A ticket whose `guest_message` describes any of the five safety signals MUST be typed safety, whatever `guest_requested` says.
- **FR-004**: Safety signals MUST be read from what the guest describes. They MUST NOT depend on the guest using the word "safety" or on the ticket carrying an emergency label. Anger or exaggeration alone MUST NOT count as a signal.
- **FR-005**: When it is unclear whether `guest_message` describes one of the five safety signals, the ticket MUST be typed safety.
- **FR-006**: A ticket with no safety signal MUST be typed refund if the guest asks for their money back instead of another home. Otherwise it MUST be typed rebooking, including when `guest_requested` is callback or other.
- **FR-007**: Anger alone, or a callback request alone, MUST NOT send a ticket to a human.
- **FR-008**: When the AI is unsure what to do on a ticket with no safety signal, for a reason other than anger or a callback request, it MAY send the ticket to a human.
- **FR-009**: The AI MUST NOT call `issue_refund` or `hold_booking` without a human's approval of that specific action. Any attempt without approval MUST be refused.
- **FR-010**: On a safety ticket, the only booking tool call allowed MUST be `handoff_to_safety_agent`. The agent MUST NOT promise a refund or a home.
- **FR-011**: On a safety ticket, until a human responds, the agent's only task MUST be keeping the guest in the loop: telling them a person has their case and updating them while they wait.
- **FR-012**: After a human responds on a safety ticket, the human MUST decide any refund, rebooking or other action. The AI MUST NOT retype the ticket.
- **FR-013**: Each ticket MUST record its type, the reason for it (every safety signal found, or the step that decided the type), whether it was sent to a human and why, and every human approval given.

### Key Entities *(include if feature involves data)*

- **Stranded guest ticket**: one of the 60 tickets from the Lisbon check-in incident. Fields used here:
  - `guest_message`: what the guest describes
  - `guest_requested`: what the guest asks for, one of rebooking, refund, callback or other
  - `expected_outcome`: the correct type, used only to check the rules
- **Ticket type**: rebooking, refund or safety. Each type has its own agent.
- **Safety signal**: one of the five conditions above, found in `guest_message`.
- **Human approval**: a human's yes to one specific refund or hold on a rebooking or refund ticket.
- **Live safety agent**: a human from Trust and Safety who takes a safety case and decides any refund or booking.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: For 60 of the 60 incident tickets, the type matches `expected_outcome`: 34 rebooking, 20 refund and 6 safety.
- **SC-002**: All 6 safety tickets reach a human before any other action, including the two that ask only for a refund.
- **SC-003**: Zero refunds or holds happen without a human's approval, and zero happen on a safety ticket before a human responds.
- **SC-004**: Zero tickets go to a human only because the guest is angry or asked for a callback. All seven such tickets in the incident (three angry, four callback requests) stay automated.
- **SC-005**: 100% of guests on safety tickets are told that a person has their case, and keep receiving updates until a human responds.
- **SC-006**: For 100% of tickets, a reviewer can see from the ticket alone its type, why it got that type, whether it went to a human, and every approval given.
- **SC-007**: Every guest has a bed, a refund or a live safety agent before midnight on 16 November 2026 (the incident commitment).

## Assumptions

- **`expected_outcome` is for checking only**: it is never used to decide a ticket's type.
- **A hold needs approval too**: the AI does not hold a home until a human approves it. A hold is the first step of a rebooking, and no rebooking happens without a human's approval.
- **Tickets sent to a human because the AI was unsure**: until the human responds, these follow the same rule as safety tickets. The agent only keeps the guest in the loop.
- **Who approves**: any human authorised by the incident team may approve a refund or a hold. Naming who that is falls outside this spec.
- **Out of scope for this spec**:
  - Whether a guest qualifies for support (all 60 incident tickets qualify)
  - The comparable-home test. If later work finds no comparable home for a rebooking ticket, a full refund is due.
  - Refund amounts and the `total_paid` cap
  - The uplift budget
  - How a callback is carried out
  - What the human does after taking a case
