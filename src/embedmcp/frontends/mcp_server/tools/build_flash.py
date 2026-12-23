"""Build, flash and reset tools."""

from __future__ import annotations

from typing import Any, Literal

from mcp.server.mcpserver import Context, MCPServer
from mcp.types import InputRequiredResult, ToolAnnotations

from embedmcp.core.lab import Lab
from embedmcp.frontends.mcp_server.tools import _confirm
from embedmcp.frontends.mcp_server.tools._progress import with_progress


def register(server: MCPServer, lab: Lab) -> None:
    @server.tool(annotations=ToolAnnotations(read_only_hint=False, idempotent_hint=True, open_world_hint=False))
    async def build(target: str, ctx: Context, variant: str | None = None) -> dict[str, Any]:
        """Build the target's firmware. Artifacts (and the full log) are returned as file
        references and become the default image for flash. On failure the error carries the
        log tail. ``variant`` picks a build variant declared in the target profile."""
        return await with_progress(ctx, lab.build, target, variant)

    @server.tool(annotations=ToolAnnotations(destructive_hint=True, idempotent_hint=True, open_world_hint=False))
    async def flash(
        target: str,
        ctx: Context,
        image: str | None = None,
        erase: bool = False,
        verify: bool = True,
        confirm: bool = False,
    ) -> dict[str, Any]:
        """Program firmware into the target through its debug probe. ``image`` is a build
        artifact name or a file path; default is the image of the last build. ``erase`` wipes
        the whole flash first: the target profile must allow it, and the user must agree,
        asked here if the client supports it, else pass ``confirm`` once they did."""
        answered = _confirm.answer(ctx)  # the user's answer, when the client calls again
        result = await with_progress(ctx, lab.flash, target, image, erase, verify, confirm or bool(answered))
        if answered is None and _confirm.needs_confirmation(result):
            asked = await _confirm.ask(ctx, result)
            if isinstance(asked, InputRequiredResult):
                return asked  # type: ignore[return-value]  # the client asks and calls again
            if asked:
                result = await with_progress(ctx, lab.flash, target, image, erase, verify, True)
        return result

    @server.tool(annotations=ToolAnnotations(read_only_hint=False, open_world_hint=False))
    def reset(target: str, kind: Literal["hard", "soft", "halt"] = "hard") -> dict[str, Any]:
        """Reset the target. ``halt`` keeps the core halted after reset. Follow with
        console_expect to wait for the boot log."""
        return lab.reset(target, kind).to_dict()
