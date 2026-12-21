"""Signals: names from the target's wiring resolved to logic analyzer channels, and what a
capture shows on each of them (levels, edges, frequency, duty cycle)."""

from __future__ import annotations

import csv
import re
from pathlib import Path
from typing import Any

from embedmcp.bench.capabilities.logic import Capture
from embedmcp.core.errors import ConfigError, InvalidArgument
from embedmcp.core.target import Target

_CHANNEL = re.compile(r"ch(\d+)")


def logic_channels(target: Target, signals: list[str]) -> list[int]:
    """The logic analyzer channel of each signal, as the target's ``wiring`` gives it
    (``PWM_OUT: {la: la.ch0}``): the resource must be the one of the ``logic`` capability."""
    profile = target.profile
    spec = profile.capabilities.get("logic")
    analyzer = profile.resource_name(spec.resource) if spec and spec.resource else None
    wired = sorted(s for s, w in profile.wiring.items() if "la" in w)
    channels = []
    for signal in signals:
        ref = profile.wiring.get(signal, {}).get("la")
        if ref is None:
            raise InvalidArgument(f"signal '{signal}' is not wired to a logic analyzer", available=wired)
        resource, _, channel = ref.partition(".")
        if analyzer is not None and profile.resource_name(resource) != analyzer:
            raise ConfigError(
                f"{target.name}: signal '{signal}' is wired to '{resource}', "
                f"but the logic capability uses '{analyzer}'"
            )
        match = _CHANNEL.fullmatch(channel)
        if match is None:
            raise ConfigError(f"{target.name}: wiring of '{signal}' must look like '{resource}.ch0', got '{ref}'")
        channels.append(int(match.group(1)))
    return channels


def read_capture(capture: Capture) -> list[tuple[float, tuple[int, ...]]]:
    """Rows of (time, levels) from the capture's CSV, one level per channel."""
    with Path(capture.path).open(newline="") as f:
        reader = csv.reader(f)
        next(reader, None)  # header
        n = len(capture.channels)
        return [(float(row[0]), tuple(int(v) for v in row[1 : n + 1])) for row in reader if row]


def write_capture(rows: list[tuple[float, tuple[int, ...]]], names: list[str], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["time_s", *names])
        for t, levels in rows:
            writer.writerow([f"{t:.9f}", *levels])


def summarize(rows: list[tuple[float, tuple[int, ...]]], index: int, start: float, end: float) -> dict[str, Any]:
    """Levels, edges, frequency and duty cycle of one channel between ``start`` and ``end``.

    Frequency and duty cycle are measured over whole periods (first to last rising edge),
    so they need two rising edges; ``high_fraction`` is the share of the whole capture.
    """
    changes: list[tuple[float, int]] = []
    for t, levels in rows:
        if t > end:
            break
        level = levels[index]
        if not changes or changes[-1][1] != level:
            changes.append((max(t, start), level))
    if not changes:
        return {"level_start": None, "level_end": None, "rising_edges": 0, "falling_edges": 0,
                "frequency_hz": None, "duty_cycle": None, "high_fraction": None}
    rising = [t for (t, level), (_, before) in zip(changes[1:], changes) if level and not before]
    falling = len(changes) - 1 - len(rising)

    def high_time(a: float, b: float) -> float:
        total = 0.0
        for i, (t, level) in enumerate(changes):
            until = changes[i + 1][0] if i + 1 < len(changes) else end
            if level:
                total += max(0.0, min(until, b) - max(t, a))
        return total

    out: dict[str, Any] = {
        "level_start": changes[0][1],
        "level_end": changes[-1][1],
        "rising_edges": len(rising),
        "falling_edges": falling,
        "frequency_hz": None,
        "duty_cycle": None,
        "high_fraction": round(high_time(start, end) / (end - start), 4) if end > start else None,
    }
    if len(rising) >= 2:
        span = rising[-1] - rising[0]
        out["frequency_hz"] = round((len(rising) - 1) / span, 3)
        out["duty_cycle"] = round(high_time(rising[0], rising[-1]) / span, 4)
    return out


def describe(signal: str, stats: dict[str, Any]) -> str:
    if stats["frequency_hz"] is not None:
        return f"{signal} {stats['frequency_hz']:g} Hz, duty {stats['duty_cycle'] * 100:.1f} %"
    if stats["level_start"] is None:
        return f"{signal} no data"
    if stats["rising_edges"] + stats["falling_edges"] == 0:
        return f"{signal} {'high' if stats['level_start'] else 'low'}"
    return f"{signal} {stats['rising_edges']} rising, {stats['falling_edges']} falling edge(s)"
