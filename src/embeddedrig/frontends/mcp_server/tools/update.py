"""Software update tools: device_update, update_status, image_info."""

from __future__ import annotations

from typing import Any

from mcp.server.mcpserver import Context, MCPServer
from mcp.types import ToolAnnotations

from embeddedrig.core.lab import Lab
from embeddedrig.frontends.mcp_server.tools._progress import with_progress


def register(server: MCPServer, lab: Lab) -> None:
    @server.tool(annotations=ToolAnnotations(destructive_hint=True, open_world_hint=False))
    async def device_update(
        target: str, ctx: Context, image: str | None = None, version: str | None = None
    ) -> dict[str, Any]:
        """Update the device through its own update path (e.g. REST + IAP), the way a user
        would, not through the debug probe. The phases (prepare, upload, verify, activate,
        reconnect, check) come from the target profile. ``image``: an artifact name or a path
        (default: the last build's image). ``version``: the version the device must run
        afterwards. A failure (update_failed) names the phase and the device's reason."""
        return await with_progress(ctx, lab.device_update, target, image, version)

    @server.tool(annotations=ToolAnnotations(read_only_hint=True, open_world_hint=False))
    def update_status(target: str) -> dict[str, Any]:
        """The version the device runs and the update state it reports (e.g. a verified
        image waiting to be applied, or the last error)."""
        return lab.update_status(target).to_dict()

    @server.tool(annotations=ToolAnnotations(read_only_hint=True, open_world_hint=False))
    def image_info(target: str, image: str | None = None) -> dict[str, Any]:
        """Size, CRC-32 and the version an update image names, without updating: e.g. to know
        which version the device should run after flashing it. ``image``: as for
        device_update."""
        return lab.image_info(target, image).to_dict()
