"""Test tools: test_run, journal_export."""

from __future__ import annotations

from typing import Any

from mcp.server.mcpserver import Context, MCPServer
from mcp.types import ToolAnnotations

from embeddedrig.core.lab import Lab
from embeddedrig.frontends.mcp_server.tools._progress import with_progress


def register(server: MCPServer, lab: Lab) -> None:
    @server.tool(annotations=ToolAnnotations(destructive_hint=True, open_world_hint=False))
    async def test_run(
        target: str,
        ctx: Context,
        suite: str | None = None,
        filter: str | None = None,
        image: str | None = None,
        baseline: str | None = None,
    ) -> dict[str, Any]:
        """Run one of the target's bench suites (pytest, from the target profile's ``tests``)
        on the bench and return each test's outcome, duration and failure message; the JUnit
        XML and the output are artifacts. ``suite``: needed when the target has several.
        ``filter``: a pytest -k expression. ``image``/``baseline``: the image under test and
        the one the bench returns to, as for device_update. The tests may flash, reset and
        update the device; the target is busy for everything else until the run ends."""
        return await with_progress(ctx, lab.test_run, target, suite, filter, image, baseline)

    @server.tool(annotations=ToolAnnotations(read_only_hint=True, idempotent_hint=True, open_world_hint=False))
    def journal_export(target: str, since: int | None = None, holder: str | None = None) -> dict[str, Any]:
        """Turn the journaled operations on ``target`` into a pytest file (``data.code``) that
        replays them through EmbeddedRig's pytest plugin, so an exploratory session becomes a
        CI test. Each step must succeed, or fail with the recorded code, again; results are not
        compared, so add assertions where they matter. ``since``: a journal cursor (from
        embeddedrig://journal) to start after, e.g. where this session began; ``holder``: only one
        session's operations. ``data.skipped`` lists what was left out and why (bench failures,
        bad calls, hold, test_run)."""
        return lab.journal_export(target, since, holder).to_dict()
