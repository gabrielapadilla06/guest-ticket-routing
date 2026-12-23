"""Asking the human operator to approve a refund, a hold or a booking.

MCP has two ways for a tool to ask the person at the client a question:

* Older connections (handshake era): the server sends an elicitation request
  and waits for the answer inside the same tool call (`ctx.elicit`).
* 2026-07-28 connections: the tool returns an `InputRequiredResult`. The client
  asks the person, then calls the tool again with the answer. Anything the tool
  worked out on the first call travels in `request_state`, which the framework
  seals so the client cannot change it.

`ask_human` hides the difference. A tool calls it, returns any
`InputRequiredResult` it gets back unchanged, and otherwise reads `approved`.
Without a clear yes, nothing is approved.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

import mcp_types
from fastmcp import Context
from fastmcp.server.elicitation import handle_elicit_accept, parse_elicit_response_type


@dataclass
class Approval:
    approved: bool
    detail: str
    state: dict[str, Any] = field(default_factory=dict)


def _config():
    return parse_elicit_response_type(
        bool,
        response_title="Approve",
        response_description="Tick to approve. Leave unticked or decline to stop.",
    )


def previous_state(ctx: Context) -> dict[str, Any] | None:
    """What this tool stored on its first call, when it is now being called again
    with the human's answer (2026-07-28 connections only)."""
    if not ctx._is_modern_protocol() or ctx.input_responses is None:
        return None
    if not ctx.request_state:
        return None
    return json.loads(ctx.request_state)


async def ask_human(
    ctx: Context,
    key: str,
    message: str,
    state: dict[str, Any] | None = None,
) -> Approval | mcp_types.InputRequiredResult:
    config = _config()
    state = state or {}

    if ctx._is_modern_protocol():
        responses = ctx.input_responses
        if responses is None or key not in responses:
            request = mcp_types.ElicitRequest(
                params=mcp_types.ElicitRequestFormParams(
                    message=message, requested_schema=config.schema
                )
            )
            return mcp_types.InputRequiredResult(
                input_requests={key: request}, request_state=json.dumps(state)
            )
        answer = responses[key]
        saved = previous_state(ctx) or state
        return _decide(config, getattr(answer, "action", None), getattr(answer, "content", None), saved)

    try:
        result = await ctx.elicit(
            message,
            bool,
            response_title="Approve",
            response_description="Tick to approve. Leave unticked or decline to stop.",
        )
    except Exception as exc:  # the client cannot ask a person: nothing is approved
        return Approval(False, f"No human could be asked for approval ({exc}).", state)
    if result.action != "accept":
        return Approval(False, _not_accepted(result.action), state)
    return Approval(bool(result.data), "Approved by the human." if result.data else "The human did not tick Approve.", state)


def _not_accepted(action: str | None) -> str:
    if action == "decline":
        return "The human declined. Nothing was done."
    # "cancel" means the request was dismissed without a yes or a no.
    return "No human has approved this yet. Nothing was done: it waits for a human."


def _decide(config, action: str | None, content: Any, state: dict[str, Any]) -> Approval:
    if action != "accept":
        return Approval(False, _not_accepted(action), state)
    try:
        value = bool(handle_elicit_accept(config, content).data)
    except Exception:
        return Approval(False, "The human's answer could not be read.", state)
    if not value:
        return Approval(False, "The human did not tick Approve.", state)
    return Approval(True, "Approved by the human.", state)
