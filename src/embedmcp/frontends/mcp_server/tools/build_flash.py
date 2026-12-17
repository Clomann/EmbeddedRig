"""Build, flash and reset tools."""

from __future__ import annotations

from typing import Any, Literal

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

from embedmcp.core.lab import Lab


def register(server: MCPServer, lab: Lab) -> None:
    @server.tool(annotations=ToolAnnotations(read_only_hint=False, idempotent_hint=True, open_world_hint=False))
    def build(target: str, variant: str | None = None) -> dict[str, Any]:
        """Build the target's firmware. Artifacts (and the full log) are returned as file
        references and become the default image for flash. On failure the error carries the
        log tail. ``variant`` picks a build variant declared in the target profile."""
        return lab.build(target, variant).to_dict()

    @server.tool(annotations=ToolAnnotations(destructive_hint=True, idempotent_hint=True, open_world_hint=False))
    def flash(target: str, image: str | None = None, erase: bool = False, verify: bool = True) -> dict[str, Any]:
        """Program firmware into the target through its debug probe. ``image`` is a build
        artifact name or a file path; default is the image of the last build. ``erase`` wipes
        the whole flash first and must be allowed by the target profile."""
        return lab.flash(target, image, erase, verify).to_dict()

    @server.tool(annotations=ToolAnnotations(read_only_hint=False, open_world_hint=False))
    def reset(target: str, kind: Literal["hard", "soft", "halt"] = "hard") -> dict[str, Any]:
        """Reset the target. ``halt`` keeps the core halted after reset. Follow with
        console_expect to wait for the boot log."""
        return lab.reset(target, kind).to_dict()
