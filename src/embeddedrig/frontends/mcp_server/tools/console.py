"""Console tools: send, read with cursors, expect."""

from __future__ import annotations

from typing import Any

from mcp.server.mcpserver import Context, MCPServer
from mcp.types import ToolAnnotations

from embeddedrig.core.lab import Lab
from embeddedrig.frontends.mcp_server.tools._progress import with_progress

_READS = ToolAnnotations(read_only_hint=True, open_world_hint=False)


def register(server: MCPServer, lab: Lab) -> None:
    @server.tool(annotations=ToolAnnotations(read_only_hint=False, open_world_hint=False))
    def console_send(target: str, data: str, newline: bool = True) -> dict[str, Any]:
        """Type text on the target's console (e.g. a shell command). ``newline`` appends the
        console's line ending."""
        return lab.console_send(target, data, newline).to_dict()

    @server.tool(annotations=_READS)
    def console_read(target: str, since: int | None = None, max_chars: int = 4000) -> dict[str, Any]:
        """Read console output. Without ``since`` it returns what arrived since the previous
        read; pass a cursor (``end`` of an earlier result) to read from there. Output is
        buffered in the background, so nothing is lost between calls."""
        return lab.console_read(target, since, max_chars).to_dict()

    @server.tool(annotations=_READS)
    async def console_expect(
        target: str, pattern: str, ctx: Context, timeout_s: float = 5.0, since: int | None = None
    ) -> dict[str, Any]:
        """Wait until a regex appears in the console output; named groups are returned. By
        default only output after the last reset, flash, send or match is searched. On timeout
        the error carries the output tail."""
        return await with_progress(ctx, lab.console_expect, target, pattern, timeout_s, since)
