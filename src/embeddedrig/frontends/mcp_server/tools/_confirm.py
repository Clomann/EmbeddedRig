"""Asks the user to confirm a dangerous operation through MCP elicitation.

The core refuses a dangerous operation that the profile allows but nobody confirmed
(``safety_refused`` with ``needs_confirmation``). A tool then asks the user:

- on a 2026-07-28 connection it returns an ``InputRequiredResult``; the client asks the user and
  calls the tool again with the answer in ``ctx.input_responses``
- on an older connection with a back channel it sends ``elicitation/create`` and waits

A client that can't ask, a decline or a cancel leaves the refusal as it is; the caller can then
pass ``confirm`` once the user agreed.
"""

from __future__ import annotations

from typing import Any

from mcp.server.mcpserver import Context
from mcp.types import ElicitRequest, ElicitRequestFormParams, ElicitResult, InputRequiredResult
from pydantic import BaseModel

KEY = "confirm"


class Confirmation(BaseModel):
    confirm: bool = False


def needs_confirmation(result: dict[str, Any]) -> bool:
    error = result.get("error") or {}
    return error.get("code") == "safety_refused" and bool((error.get("details") or {}).get("needs_confirmation"))


def answer(ctx: Context) -> bool | None:
    """The user's answer from a previous round (2026-07-28), ``None`` if there was none."""
    try:
        response = (ctx.input_responses or {}).get(KEY)
    except ValueError:  # called outside a client request
        return None
    if not isinstance(response, ElicitResult):
        return None
    return response.action == "accept" and bool((response.content or {}).get("confirm"))


async def ask(ctx: Context, result: dict[str, Any]) -> bool | InputRequiredResult:
    """Ask whether to go ahead with the refused operation: ``True`` if the user agreed now,
    ``False`` if not (or nobody can be asked), or an ``InputRequiredResult`` for the tool to
    return so that the client asks and calls again."""
    message = f"{result['summary']}. Go ahead?"
    try:
        reply = await ctx.elicit(message, Confirmation)
    except Exception:  # noqa: BLE001 - no back channel (2026-07-28 or no request): try the other way
        return _input_required(ctx, message)
    return reply.action == "accept" and bool(reply.data.confirm)


def _input_required(ctx: Context, message: str) -> bool | InputRequiredResult:
    try:
        capabilities = ctx.client_capabilities
    except ValueError:  # called outside a client request
        return False
    if capabilities is None or capabilities.elicitation is None:
        return False
    schema = {"type": "object", "properties": {KEY: {"type": "boolean", "title": "Go ahead"}}, "required": [KEY]}
    request = ElicitRequest(params=ElicitRequestFormParams(message=message, requested_schema=schema))
    return InputRequiredResult(input_requests={KEY: request})
