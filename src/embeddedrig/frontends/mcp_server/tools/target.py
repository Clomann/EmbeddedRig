"""Discovery and lifecycle tools: target_list, target_describe, bench_status, acquire/release, ensure_state."""

from __future__ import annotations

from typing import Any

from mcp.server.mcpserver import Context, MCPServer
from mcp.types import ToolAnnotations

from embeddedrig.core.lab import Lab
from embeddedrig.frontends.mcp_server.tools._progress import with_progress

_READ_ONLY = ToolAnnotations(read_only_hint=True, idempotent_hint=True, open_world_hint=False)


def register(server: MCPServer, lab: Lab) -> None:
    @server.tool(annotations=_READ_ONLY)
    def target_list() -> dict[str, Any]:
        """List all configured targets (board, bench, device API, number of config problems)."""
        return lab.list_targets().to_dict()

    @server.tool(annotations=_READ_ONLY)
    def target_describe(target: str) -> dict[str, Any]:
        """Describe a target: capabilities with the selected implementation (or why none
        fits), device interfaces, device API operations with argument schemas, states,
        actions and signal wiring."""
        return lab.describe_target(target).to_dict()

    @server.tool(annotations=ToolAnnotations(read_only_hint=True, open_world_hint=True))
    def bench_status(bench: str | None = None) -> dict[str, Any]:
        """Check which bench resources (ports, endpoints, instruments) are present.
        ``bench`` may also be a target, for the resources it uses. Omit it to check all benches."""
        return lab.bench_status(bench).to_dict()

    @server.tool(annotations=ToolAnnotations(read_only_hint=False, idempotent_hint=True, open_world_hint=False))
    def target_acquire(target: str) -> dict[str, Any]:
        """Lease a target and its bench resources for this session. Operations on a target take
        the lease automatically; acquire it explicitly to fail fast if someone else holds it.
        The lease is released after the server's idle time without operations on the target."""
        return lab.acquire(target).to_dict()

    @server.tool(annotations=ToolAnnotations(read_only_hint=False, idempotent_hint=True, open_world_hint=False))
    def target_release(target: str) -> dict[str, Any]:
        """Close the target's ports and probe sessions and release its lease, so other
        sessions or test runs can use it."""
        return lab.release(target).to_dict()

    @server.tool(annotations=ToolAnnotations(read_only_hint=False, idempotent_hint=True, open_world_hint=False))
    async def ensure_state(target: str, state: str, ctx: Context, force: bool = False) -> dict[str, Any]:
        """Bring the target into a named state from its profile (e.g. 'app': build, flash if
        the image differs, reset, wait for the boot banner). Does nothing if the target is
        already there and untouched since; ``force`` runs the steps anyway. The result lists
        every step; on failure, which step failed and why."""
        return await with_progress(ctx, lab.ensure_state, target, state, force)
