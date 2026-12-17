"""Device API tools: operations on the product's own interfaces, and raw access."""

from __future__ import annotations

from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

from embedmcp.core.lab import Lab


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

    @server.tool(annotations=ToolAnnotations(read_only_hint=True, open_world_hint=False))
    def device_interfaces(target: str) -> dict[str, Any]:
        """Open the target's device interfaces and report for each whether the device answers
        (health check for HTTP, an open port for serial)."""
        return lab.device_interfaces(target).to_dict()

    @server.tool(annotations=ToolAnnotations(read_only_hint=False, open_world_hint=False))
    def http_request(target: str, iface: str, method: str, path: str, body: Any = None) -> dict[str, Any]:
        """Raw HTTP request on a REST interface, for exploring endpoints the API profile does
        not declare yet. Returns status, headers and the (JSON-decoded) body. Add what you
        learn to the API profile and use device_call from then on."""
        return lab.http_request(target, iface, method, path, body).to_dict()
