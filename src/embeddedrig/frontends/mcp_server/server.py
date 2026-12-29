"""MCP server setup: transports (stdio, HTTP), tool and resource registration."""

from __future__ import annotations

import difflib
import json
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Literal

from mcp.server.mcpserver import Context, MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from mcp_types import CallToolResult, InputRequiredResult, TextContent

from embeddedrig import __version__
from embeddedrig.core import renamed
from embeddedrig.core.config.loader import default_profile_folders
from embeddedrig.core.errors import InvalidArgument
from embeddedrig.core.lab import Lab
from embeddedrig.core.results import Result
from embeddedrig.frontends.mcp_server import resources
from embeddedrig.frontends.mcp_server.tools import (
    build_flash,
    can,
    console,
    debug,
    device,
    gpio,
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
LOOPBACK = ("127.0.0.1", "localhost", "::1")
ALL_ADDRESSES = ("0.0.0.0", "::", "")
LOOPBACK_NAMES = ("127.0.0.1", "localhost", "[::1]")


class _Server(MCPServer):
    """Takes calls with old names of tools and arguments too; ``list_tools`` has the new ones only.
    An argument that a tool doesn't have is an error: the SDK would leave it out without a word, and
    ``flash`` with a misspelt ``slot`` would flash another core."""

    async def call_tool(
        self, name: str, arguments: dict[str, Any], context: Context[Any, Any] | None = None
    ) -> CallToolResult | InputRequiredResult:
        name, notes = renamed.operation(name)
        arguments, old_names = renamed.arguments(name, arguments)
        notes += old_names
        if problem := await self._unknown_argument(name, arguments):
            failed = Result.failure(InvalidArgument(problem)).to_dict()
            return CallToolResult(content=[TextContent(type="text", text=json.dumps(failed, indent=2))],
                                  structured_content=failed)
        result = await super().call_tool(name, arguments, context)
        if notes and isinstance(result, CallToolResult) and isinstance(result.structured_content, dict):
            result.structured_content["warnings"] = [*notes, *result.structured_content.get("warnings", [])]
            result.content = [TextContent(type="text", text=json.dumps(result.structured_content, indent=2))]
        return result

    async def _unknown_argument(self, name: str, arguments: dict[str, Any]) -> str | None:
        tool = next((t for t in await self.list_tools() if t.name == name), None)
        known = tool.input_schema.get("properties", {}) if tool else arguments  # an unknown tool: the SDK says so
        for key in arguments:
            if key not in known:
                close = difflib.get_close_matches(key, known, 1)
                hint = f", did you mean '{close[0]}'?" if close else f" (it has: {', '.join(known) or 'none'})"
                return f"{name} has no argument '{key}'{hint}"
        return None


def create_server(lab: Lab) -> MCPServer:
    server = _Server(name="embeddedrig", version=__version__, instructions=INSTRUCTIONS)
    target_tools.register(server, lab)
    build_flash.register(server, lab)
    console.register(server, lab)
    can.register(server, lab)
    gpio.register(server, lab)
    device.register(server, lab)
    signals.register(server, lab)
    update.register(server, lab)
    tests.register(server, lab)
    elf_tools.register(server, lab)
    debug.register(server, lab)
    resources.register(server, lab)
    return server


def _security(host: str, allowed: Sequence[str]) -> TransportSecuritySettings:
    """Which Host and Origin headers to accept, against web pages that reach the server through
    the user's browser: local names, the address it listens on, and ``allowed``. The SDK's default
    would take everything on an address that isn't local, also in a container whose port is
    published on the host's loopback."""
    names = [*LOOPBACK_NAMES, *allowed]
    if host not in (*LOOPBACK, *ALL_ADDRESSES):
        names.append(f"[{host}]" if ":" in host else host)
    hosts = [h for name in names for h in (name, f"{name}:*")]
    return TransportSecuritySettings(allowed_hosts=hosts, allowed_origins=[f"http://{h}" for h in hosts])


def run(
    profiles: Sequence[Path] | None = None,
    transport: Literal["stdio", "streamable-http"] = "stdio",
    lease_idle_s: float | None = LEASE_IDLE_S,
    host: str = "127.0.0.1",
    port: int = 8000,
    allowed_hosts: Sequence[str] = (),
) -> None:
    lab = Lab(profiles or default_profile_folders(), lease_idle_s=lease_idle_s)
    try:
        server = create_server(lab)
        off, problems = lab.switch_off_unused()
        for line in [f"switched off, as nobody uses it: {', '.join(off)}"] * bool(off) + problems:
            print(line, file=sys.stderr)
        if transport == "stdio":
            server.run("stdio")
        else:
            if host not in LOOPBACK:
                print(
                    f"warning: serving on {host}:{port} without a login: whoever reaches it can flash and "
                    "power the targets. Prefer 127.0.0.1 and an SSH tunnel. Clients that use another name for "
                    "it than its address or localhost need --allowed-host NAME.",
                    file=sys.stderr,
                )
            server.run(
                "streamable-http", host=host, port=port, transport_security=_security(host, allowed_hosts)
            )
    finally:
        lab.close()
