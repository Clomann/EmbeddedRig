"""MCP server setup: transports (stdio, HTTP), tool and resource registration."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Literal

from mcp.server.mcpserver import MCPServer

from embedmcp import __version__
from embedmcp.core.lab import Lab
from embedmcp.frontends.mcp_server.tools import build_flash, console
from embedmcp.frontends.mcp_server.tools import target as target_tools

INSTRUCTIONS = """\
Automation for embedded integration tests. Start with target_list, then target_describe
to see a target's capabilities, device interfaces and operations. Every tool returns
{ok, summary, data, artifacts, warnings, error}; when a capability has no implementation,
'rejected' lists the reason for each candidate. The first operation on a target leases it
for this session; call target_release when done so tests or other sessions can use it.
"""


def default_profiles_root() -> Path:
    return Path(os.environ.get("EMBEDMCP_PROFILES", "profiles")).resolve()


def create_server(lab: Lab) -> MCPServer:
    server = MCPServer(name="embedmcp", version=__version__, instructions=INSTRUCTIONS)
    target_tools.register(server, lab)
    build_flash.register(server, lab)
    console.register(server, lab)
    return server


def run(
    profiles: Path | None = None,
    transport: Literal["stdio", "streamable-http"] = "stdio",
) -> None:
    lab = Lab(profiles or default_profiles_root())
    create_server(lab).run(transport)
