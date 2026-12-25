"""MCP server setup: transports (stdio, HTTP), tool and resource registration."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Literal

from mcp.server.mcpserver import MCPServer

from embeddedrig import __version__
from embeddedrig.core.lab import Lab
from embeddedrig.frontends.mcp_server import resources
from embeddedrig.frontends.mcp_server.tools import (
    build_flash,
    can,
    console,
    debug,
    device,
    signals,
    tests,
    update,
)
from embeddedrig.frontends.mcp_server.tools import elf as elf_tools
from embeddedrig.frontends.mcp_server.tools import target as target_tools

INSTRUCTIONS = """\
Automation for embedded integration tests. Start with target_list, then target_describe
to see a target's capabilities, device interfaces and operations. Every tool returns
{ok, summary, data, artifacts, warnings, error}; when a capability has no implementation,
'rejected' lists the reason for each candidate. The first operation on a target leases it
for this session; call target_release when done so tests or other sessions can use it. A
lease is also released after a while without operations on the target (target_describe
shows how long); the next operation takes it again if nobody else has.
Device API operations (target_describe lists them with schemas) run with device_call on any
interface the profile binds them to; pass via to pick one, e.g. to compare REST and serial.
Debugging runs through debug_attach (halts the core) to debug_detach; debug_call reaches the
debugger's other tools in that session. While it is attached, flash, reset and power are
refused. debug_mode direct frees the GDB servers for a debugger outside EmbeddedRig (an IDE's).
Resources show the bench without acting on it: embeddedrig://profiles (resolved profiles),
embeddedrig://leases, embeddedrig://journal (operations by every session, test run and CLI call) and
embeddedrig://<target>/console (buffered output, without moving the console_read cursor).
"""

LEASE_IDLE_S = 300.0


def default_profiles_root() -> Path:
    return Path(os.environ.get("EMBEDDEDRIG_PROFILES", "profiles")).resolve()


def create_server(lab: Lab) -> MCPServer:
    server = MCPServer(name="embeddedrig", version=__version__, instructions=INSTRUCTIONS)
    target_tools.register(server, lab)
    build_flash.register(server, lab)
    console.register(server, lab)
    can.register(server, lab)
    device.register(server, lab)
    signals.register(server, lab)
    update.register(server, lab)
    tests.register(server, lab)
    elf_tools.register(server, lab)
    debug.register(server, lab)
    resources.register(server, lab)
    return server


def run(
    profiles: Path | None = None,
    transport: Literal["stdio", "streamable-http"] = "stdio",
    lease_idle_s: float | None = LEASE_IDLE_S,
    host: str = "127.0.0.1",
    port: int = 8000,
) -> None:
    lab = Lab(profiles or default_profiles_root(), lease_idle_s=lease_idle_s)
    try:
        server = create_server(lab)
        if transport == "stdio":
            server.run("stdio")
        else:
            server.run("streamable-http", host=host, port=port)
    finally:
        lab.close()
