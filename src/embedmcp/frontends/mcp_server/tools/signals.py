"""Signal tools: signal_capture, signal_measure."""

from __future__ import annotations

from typing import Any, Literal

from mcp.server.mcpserver import Context, MCPServer
from mcp.types import ToolAnnotations

from embedmcp.core.lab import Lab
from embedmcp.frontends.mcp_server.tools._progress import with_progress


def register(server: MCPServer, lab: Lab) -> None:
    @server.tool(annotations=ToolAnnotations(read_only_hint=True, open_world_hint=False))
    async def signal_capture(
        target: str,
        signals: list[str],
        ctx: Context,
        duration_s: float = 0.1,
        sample_rate_hz: int | None = None,
        trigger: str | None = None,
        edge: Literal["rising", "falling"] = "rising",
        pre_trigger_s: float = 0.0,
        timeout_s: float = 10.0,
    ) -> dict[str, Any]:
        """Record signals with the target's logic analyzer and measure them. ``signals`` are
        names from the target's wiring (see target_describe). Each signal gets its start and
        end level, edge counts, frequency and duty cycle; the samples are a CSV file reference.
        ``trigger`` (a signal) starts recording at its ``edge``, keeping ``pre_trigger_s``
        before it; no edge within ``timeout_s`` fails with a timeout."""
        return await with_progress(
            ctx, lab.signal_capture, target, signals, duration_s, sample_rate_hz, trigger, edge,
            pre_trigger_s, timeout_s,
        )

    @server.tool(annotations=ToolAnnotations(read_only_hint=True, open_world_hint=False))
    async def signal_measure(
        target: str,
        signals: list[str],
        ctx: Context,
        quantities: list[Literal["frequency", "period", "duty_cycle", "pulse_width", "edges", "levels"]]
        | None = None,
        capture: str | None = None,
        start_s: float | None = None,
        end_s: float | None = None,
        duration_s: float = 0.1,
        sample_rate_hz: int | None = None,
        trigger: str | None = None,
        edge: Literal["rising", "falling"] = "rising",
        pre_trigger_s: float = 0.0,
        timeout_s: float = 10.0,
    ) -> dict[str, Any]:
        """Measure wired signals with the logic analyzer: frequency, period, duty cycle, pulse
        widths (high and low; count, min, max, mean in seconds), edge counts and levels (at
        both ends, time high and low). ``quantities`` picks some (default: all). Records like
        signal_capture (same arguments), or measures an earlier ``capture`` (the ``file`` a
        signal tool returned) without recording; ``start_s`` and ``end_s`` narrow the window
        (times in the capture, 0 at the trigger)."""
        return await with_progress(
            ctx, lab.signal_measure, target, signals, quantities, capture, start_s, end_s, duration_s,
            sample_rate_hz, trigger, edge, pre_trigger_s, timeout_s,
        )
