"""Signal tools: signal_capture, signal_measure, signal_decode."""

from __future__ import annotations

from typing import Any, Literal

from mcp.server.mcpserver import Context, MCPServer
from mcp.types import ToolAnnotations

from embeddedrig.core.lab import Lab
from embeddedrig.frontends.mcp_server.tools._progress import with_progress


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

    @server.tool(annotations=ToolAnnotations(read_only_hint=True, open_world_hint=False))
    async def signal_decode(
        target: str,
        decoders: list[dict[str, Any]],
        ctx: Context,
        capture: str | None = None,
        start_s: float | None = None,
        end_s: float | None = None,
        max_frames: int = 100,
        duration_s: float = 0.1,
        sample_rate_hz: int | None = None,
        trigger: str | None = None,
        edge: Literal["rising", "falling"] = "rising",
        pre_trigger_s: float = 0.0,
        timeout_s: float = 10.0,
    ) -> dict[str, Any]:
        """Decode protocols on wired signals into frames with times in seconds. Each decoder
        maps a protocol's lines to signal names, plus options (defaults in brackets):
        uart: rx and/or tx; baud [115200], bits [8], parity [none|even|odd], stop_bits [1],
        msb_first [false], inverted [false]. Frames: signal, value; ``text`` per line.
        spi: clk, mosi and/or miso, cs (optional); mode [0] (0-3), bits [8], msb_first [true],
        cs_active_high [false]. Frames: one transfer per chip select, words per data line.
        i2c: scl, sda. Frames: address, rw, data, ack (per byte, the address first).
        can: rx (logic level, e.g. a transceiver's RX); bitrate [500000], sample_point [0.75],
        inverted [false]. Frames: id, extended, rtr, dlc, data, ack.
        Frames carry ``error`` where something was wrong and ``partial`` where the capture cut
        them. Example: {"protocol": "uart", "rx": "UART_TX", "baud": 9600}; ``name`` keys the
        result. Records the decoders' signals like signal_capture (same arguments), or decodes
        an earlier ``capture`` (a signal tool's ``file``); ``start_s``/``end_s`` narrow the
        window. Each decoder returns at most ``max_frames`` frames and counts the rest."""
        return await with_progress(
            ctx, lab.signal_decode, target, decoders, capture, start_s, end_s, max_frames, duration_s,
            sample_rate_hz, trigger, edge, pre_trigger_s, timeout_s,
        )
