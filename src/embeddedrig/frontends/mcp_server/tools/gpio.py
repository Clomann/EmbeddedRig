"""GPIO tools: drive and read single lines wired to the target."""

from __future__ import annotations

import asyncio
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

from embeddedrig.core.lab import Lab


def register(server: MCPServer, lab: Lab) -> None:
    @server.tool(annotations=ToolAnnotations(read_only_hint=False, open_world_hint=False))
    async def gpio_set(target: str, signal: str, level: str, pulse_s: float | None = None) -> dict[str, Any]:
        """Drive a pin wired to the target, by its signal name: ``high``, ``low``, or ``release`` it.
        It stays driven until it is released or the target's lease ends. ``pulse_s`` drives it only for
        that many seconds, e.g. to press a button. ``target_describe`` lists the signals."""
        return (await asyncio.to_thread(lab.gpio_set, target, signal, level, pulse_s)).to_dict()

    @server.tool(annotations=ToolAnnotations(read_only_hint=True, open_world_hint=False))
    def gpio_get(target: str, signal: str) -> dict[str, Any]:
        """Read a pin wired to the target, by its signal name: ``high`` or ``low``."""
        return lab.gpio_get(target, signal).to_dict()
