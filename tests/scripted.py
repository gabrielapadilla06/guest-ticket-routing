"""A scripted stand-in for the OpenRouter model, so tests never call the API."""

import json
import re

from guest_ticket_routing.openrouter import Reply

TICKET = re.compile(r"(?:LIS-TKT|CHAT)-\d{4}(?:-\d+)?")
CLEAR_REFUND = {
    "asks_for_refund": True,
    "offers_other_option": False,
    "safety_concern": False,
    "safety_signals": [],
    "unsure": False,
    "explanation": "Asks only for a refund.",
}


def tool_call(name, args):
    return Reply(
        message={
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {"id": f"call-{name}", "type": "function",
                 "function": {"name": name, "arguments": json.dumps(args)}}
            ],
        },
        finish_reason="tool_calls",
        cost=0.001,
    )


def answer(text):
    return Reply(message={"role": "assistant", "content": text}, finish_reason="stop", cost=0.001)


class ScriptedLLM:
    """Plays every agent: triage follows `routes`, the others follow their prompts."""

    model = "scripted"

    def __init__(self, routes, safety_hands_off=True):
        self.routes = routes
        self.safety_hands_off = safety_hands_off

    async def chat(self, messages, *, tools=None, response_format=None, max_tokens=8192):
        if response_format:  # issue_refund's own reading of the guest
            danger = "slipped" in messages[1]["content"]
            reading = {**CLEAR_REFUND, "safety_concern": True,
                       "safety_signals": ["injury_or_medical_need"],
                       "explanation": "The guest is hurt."} if danger else CLEAR_REFUND
            return answer(json.dumps(reading))
        names = {tool["function"]["name"] for tool in tools}
        results = [json.loads(m["content"]) for m in messages if m["role"] == "tool"]
        tid = TICKET.search(messages[1]["content"]).group()
        if "route_ticket" in names:
            if not results:
                return tool_call("lookup_reservation", {"ticket_id": tid})
            needs, signals = self.routes[tid]
            return tool_call("route_ticket", {"guest_needs": needs, "safety_signals": signals,
                                              "reason": f"Scripted: {needs}."})
        if "hold_booking" in names:
            if len(results) == 0:
                return tool_call("lookup_reservation", {"ticket_id": tid})
            if len(results) == 1:
                return tool_call("search_open_listings", {"ticket_id": tid})
            if len(results) == 2 and results[1].get("homes"):
                return tool_call("hold_booking", {"ticket_id": tid,
                                                  "listing_id": results[1]["homes"][0]["listing_id"]})
            if len(results) == 3 and results[2].get("status") == "held":
                return tool_call("message_host", {"ticket_id": tid,
                                                  "listing_id": results[2]["hold"]["listing_id"],
                                                  "message": "Please confirm these dates."})
            return answer("We asked for your new home and will confirm it soon.")
        if "issue_refund" in names:
            if not results:
                return tool_call("issue_refund", {"ticket_id": tid})
            return answer("A person will confirm your refund.")
        if "handoff_to_safety_agent" in names:
            if not results and self.safety_hands_off:
                return tool_call("handoff_to_safety_agent",
                                 {"ticket_id": tid, "reason": "Scripted danger.", "safety_signals": []})
            return answer("A person from Trust and Safety has your case and will call you. "
                          "Are you somewhere safe right now? If you are in immediate danger, call 112.")
        raise AssertionError(f"unexpected tools {names}")
