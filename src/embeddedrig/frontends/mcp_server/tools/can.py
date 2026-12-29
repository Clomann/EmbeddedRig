"""CAN tools: send, read with cursors, expect."""

from __future__ import annotations

from typing import Any

from mcp.server.mcpserver import Context, MCPServer
from mcp.types import ToolAnnotations

from embeddedrig.core.lab import Lab
from embeddedrig.frontends.mcp_server.tools._progress import with_progress

_READS = ToolAnnotations(read_only_hint=True, open_world_hint=False)


def register(server: MCPServer, lab: Lab) -> None:
    @server.tool(annotations=ToolAnnotations(read_only_hint=False, open_world_hint=False))
    async def can_send(
        target: str, frames: list[str], ctx: Context, count: int = 1, interval_ms: float = 0.0
    ) -> dict[str, Any]:
        """Send CAN frames on the target's bus, written as for cansend: ``123#DEADBEEF``,
        ``18DB33F1#0201`` (29-bit identifier), ``123#R`` (remote), ``123##1AABB`` (CAN FD with bit
        rate switch). ``count`` sends the list that many times; ``interval_ms`` is the time from one
        frame to the next (0: as fast as the bus takes them)."""
        return await with_progress(ctx, lab.can_send, target, frames, count, interval_ms)

    @server.tool(annotations=_READS)
    def can_read(
        target: str, since: int | None = None, match: list[str] | None = None, max_frames: int = 100
    ) -> dict[str, Any]:
        """Read the frames received on the target's CAN bus. Without ``since`` it returns those
        since the previous read; the first call opens the bus, which listens from then on.
        ``match`` keeps only frames that match a pattern (``7E8``, ``7E8#0162??``, ``7E8#0162*``).
        ``counts`` has the number of frames per identifier, also of those over ``max_frames``."""
        return lab.can_read(target, since, match, max_frames).to_dict()

    @server.tool(annotations=_READS)
    async def can_expect(
        target: str, frame: str, ctx: Context, timeout_s: float = 5.0, since: int | None = None
    ) -> dict[str, Any]:
        """Wait for a CAN frame: ``7E8`` (any data), ``7E8#0162??`` (``?``: any hex digit) or
        ``7E8#0162*`` (any further data). By default only frames after the last send, reset, flash
        or match count. On timeout the error carries the last frames."""
        return await with_progress(ctx, lab.can_expect, target, frame, timeout_s, since)
