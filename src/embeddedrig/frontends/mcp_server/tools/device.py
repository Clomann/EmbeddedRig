"""Device API tools: operations on the product's own interfaces, and raw access."""

from __future__ import annotations

from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

from embeddedrig.core.lab import Lab


def register(server: MCPServer, lab: Lab) -> None:
    @server.tool(annotations=ToolAnnotations(read_only_hint=False, open_world_hint=False))
    def device_call(
        target: str, op: str, args: dict[str, Any] | None = None, via: str | None = None
    ) -> dict[str, Any]:
        """Run a device API operation (a command or a read; target_describe lists them with
        their argument and result schemas). ``via`` picks the interface (e.g. rest or
        test_api); default is the target's default interface. Arguments are checked before
        anything is sent; a result that doesn't fit the schema is an error (result_invalid)."""
        return lab.device_call(target, op, args, via).to_dict()

    @server.tool(annotations=ToolAnnotations(read_only_hint=False, open_world_hint=False))
    def device_wait(
        target: str,
        op: str,
        args: dict[str, Any] | None = None,
        via: str | None = None,
        timeout_s: float = 20.0,
        interval_s: float = 0.5,
    ) -> dict[str, Any]:
        """Repeat a device API operation every ``interval_s`` seconds until the device answers it,
        at most ``timeout_s`` seconds (code timeout after that): e.g. after a reset or a power cycle,
        before the first call. A bad operation or argument fails at once."""
        return lab.device_wait(target, op, args, via, timeout_s, interval_s).to_dict()

    @server.tool(annotations=ToolAnnotations(read_only_hint=True, open_world_hint=False))
    def device_events(
        target: str, op: str | None = None, via: str | None = None, since: int | None = None
    ) -> dict[str, Any]:
        """Read events the device sent on its own (e.g. 'measurement'), after cursor ``since``
        (default: since the previous call). Collecting starts when the interface opens, so
        call it once before the events you want to see."""
        return lab.device_events(target, op, via, since).to_dict()

    @server.tool(annotations=ToolAnnotations(read_only_hint=False, open_world_hint=False))
    def iface_send(target: str, iface: str, data: str, hex: bool = False) -> dict[str, Any]:
        """Send raw text (or hex bytes) on a stream interface such as a serial test API, to
        explore commands the API profile does not declare yet. Include the line ending."""
        return lab.iface_send(target, iface, data, hex).to_dict()

    @server.tool(annotations=ToolAnnotations(read_only_hint=True, open_world_hint=False))
    def iface_receive(target: str, iface: str, timeout_s: float = 1.0, since: int | None = None) -> dict[str, Any]:
        """Read raw text from a stream interface: everything after cursor ``since`` (default:
        since the previous receive), waiting up to ``timeout_s`` seconds for something."""
        return lab.iface_receive(target, iface, timeout_s, since).to_dict()

    @server.tool(annotations=ToolAnnotations(read_only_hint=True, open_world_hint=False))
    def iface_list(target: str) -> dict[str, Any]:
        """Open the target's device interfaces and report for each whether the device answers
        (health check for HTTP, an open port for serial)."""
        return lab.iface_list(target).to_dict()

    @server.tool(annotations=ToolAnnotations(read_only_hint=False, open_world_hint=False))
    def http_request(target: str, iface: str, method: str, path: str, body: Any = None) -> dict[str, Any]:
        """Raw HTTP request on a REST interface, for exploring endpoints the API profile does
        not declare yet. Returns status, headers and the (JSON-decoded) body. Add what you
        learn to the API profile and use device_call from then on."""
        return lab.http_request(target, iface, method, path, body).to_dict()
