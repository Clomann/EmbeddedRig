"""Signals: names from the target's wiring resolved to logic analyzer channels, and what a
capture shows on each of them (levels, edges, frequency, duty cycle, periods, pulse widths)."""

from __future__ import annotations

import csv
import re
from dataclasses import dataclass
from itertools import pairwise
from pathlib import Path
from typing import Any

from embeddedrig.bench.capabilities.logic import Capture
from embeddedrig.core.errors import ConfigError, InvalidArgument
from embeddedrig.core.target import Target

Rows = list[tuple[float, tuple[int, ...]]]

_CHANNEL = re.compile(r"ch(\d+)")
_EPS = 1e-10  # below the CSV's nanosecond resolution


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


def gpio_line(target: Target, signal: str) -> str:
    """The adapter's name for the signal's line, as the target's ``wiring`` gives it
    (``BOOT0: {gpio: pins.17}``): the resource must be the one of the ``gpio`` capability."""
    profile = target.profile
    ref = profile.wiring.get(signal, {}).get("gpio")
    if ref is None:
        wired = sorted(s for s, w in profile.wiring.items() if "gpio" in w)
        raise InvalidArgument(f"signal '{signal}' is not wired to a gpio line", available=wired)
    resource, _, line = ref.partition(".")
    spec = profile.capabilities.get("gpio")
    adapter = profile.resource_name(spec.resource) if spec and spec.resource else None
    if not line or (adapter is not None and profile.resource_name(resource) != adapter):
        raise ConfigError(f"{target.name}: wiring of '{signal}' must look like '{adapter or resource}.LINE', got '{ref}'")
    return line


def read_capture(capture: Capture) -> Rows:
    """Rows of (time, levels) from the capture's CSV, one level per channel."""
    with Path(capture.path).open(newline="") as f:
        reader = csv.reader(f)
        next(reader, None)  # header
        n = len(capture.channels)
        return [(float(row[0]), tuple(int(v) for v in row[1 : n + 1])) for row in reader if row]


def write_capture(rows: Rows, names: list[str], path: Path, end: float | None = None) -> None:
    """The signals' CSV: ``time_s``, then one column per signal. A last row at ``end`` repeats
    the levels, so the file keeps where the capture ends (as Saleae's exports do)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["time_s", *names])
        for t, levels in rows:
            writer.writerow([f"{t:.9f}", *levels])
        if end is not None and rows and rows[-1][0] < end - _EPS:
            writer.writerow([f"{end:.9f}", *rows[-1][1]])


def read_signals(path: Path) -> tuple[list[str], Rows]:
    """Signal names and rows of a file ``write_capture`` wrote."""
    try:
        with path.open(newline="") as f:
            reader = csv.reader(f)
            header = next(reader, None) or []
            names = header[1:]
            rows = [(float(r[0]), tuple(int(v) for v in r[1 : len(names) + 1])) for r in reader if r]
    except (OSError, ValueError, csv.Error) as exc:
        raise InvalidArgument(f"cannot read capture {path.name}: {exc}") from None
    if header[:1] != ["time_s"] or not rows:
        raise InvalidArgument(f"{path.name} is not a signal capture with samples")
    return names, rows


@dataclass
class Recording:
    """Samples of named signals from ``start`` to ``end``: a fresh capture, or a capture file."""

    names: list[str]
    rows: Rows
    start: float
    end: float
    path: Path

    @classmethod
    def load(cls, path: Path) -> Recording:
        """A file ``write_capture`` wrote: it starts at its first row and ends at its last."""
        names, rows = read_signals(path)
        return cls(names, rows, rows[0][0], rows[-1][0], path)

    def window(self, start_s: float | None, end_s: float | None) -> tuple[float, float]:
        """``start_s`` to ``end_s`` (default: the whole capture), checked to lie in it."""
        start = self.start if start_s is None else float(start_s)
        end = self.end if end_s is None else float(end_s)
        if not self.start - _EPS <= start < end <= self.end + _EPS:
            raise InvalidArgument(
                f"the window must end after it starts and lie in the capture, "
                f"{self.start:.9g} to {self.end:.9g} s", start_s=self.start, end_s=self.end)
        return start, end

    def changes(self, signal: str, start: float, end: float) -> list[tuple[float, int]]:
        """The signal's level at ``start``, then (time, level) of each change up to ``end``."""
        return _changes(self.rows, self.names.index(signal), start, end)


def summarize(rows: Rows, index: int, start: float, end: float) -> dict[str, Any]:
    """Levels, edges, frequency and duty cycle of one channel between ``start`` and ``end``
    (what ``signal_capture`` reports; ``measure`` has the rest)."""
    m = measure(rows, index, start, end)
    levels = m["levels"] or {}
    return {
        "level_start": levels.get("start"),
        "level_end": levels.get("end"),
        "rising_edges": m["rising_edges"],
        "falling_edges": m["falling_edges"],
        "frequency_hz": m["frequency_hz"],
        "duty_cycle": m["duty_cycle"],
        "high_fraction": levels.get("high_fraction"),
    }


# quantity -> the keys of ``measure`` that report it
QUANTITIES: dict[str, tuple[str, ...]] = {
    "frequency": ("frequency_hz",),
    "period": ("period_s",),
    "duty_cycle": ("duty_cycle",),
    "pulse_width": ("pulse_width_s",),
    "edges": ("rising_edges", "falling_edges"),
    "levels": ("levels",),
}


def measure(rows: Rows, index: int, start: float, end: float) -> dict[str, Any]:
    """Every quantity of one channel between ``start`` and ``end``.

    Frequency and duty cycle are measured over whole periods (first to last rising edge), so
    they need two rising edges. Periods (rising to rising) and pulse widths (edge to edge)
    count only those that begin and end in the window, as ``count``, ``min``, ``max`` and
    ``mean`` in seconds. ``levels`` gives the level at both ends and the time spent high and low.
    """
    changes = _changes(rows, index, start, end)
    if not changes:
        return {"frequency_hz": None, "period_s": None, "duty_cycle": None,
                "pulse_width_s": {"high": None, "low": None}, "rising_edges": 0, "falling_edges": 0,
                "levels": None}
    edges = changes[1:]
    rising = [t for t, level in edges if level]
    pulses = list(pairwise(edges))
    high = _high_time(changes, start, end, end)
    out: dict[str, Any] = {
        "frequency_hz": None,
        "period_s": _stats([b - a for a, b in pairwise(rising)]),
        "duty_cycle": None,
        "pulse_width_s": {
            "high": _stats([b - a for (a, level), (b, _) in pulses if level]),
            "low": _stats([b - a for (a, level), (b, _) in pulses if not level]),
        },
        "rising_edges": len(rising),
        "falling_edges": len(edges) - len(rising),
        "levels": {
            "start": changes[0][1],
            "end": changes[-1][1],
            "high_s": round(high, 9),
            "low_s": round(end - start - high, 9),
            "high_fraction": round(high / (end - start), 4) if end > start else None,
        },
    }
    if len(rising) >= 2:
        span = rising[-1] - rising[0]
        out["frequency_hz"] = round((len(rising) - 1) / span, 3)
        out["duty_cycle"] = round(_high_time(changes, rising[0], rising[-1], end) / span, 4)
    return out


def _changes(rows: Rows, index: int, start: float, end: float) -> list[tuple[float, int]]:
    """(time, level) of channel ``index``: its level at ``start``, then each change up to ``end``."""
    changes: list[tuple[float, int]] = []
    for t, levels in rows:
        if t > end:
            break
        level = levels[index]
        if t <= start:
            changes = [(start, level)]
        elif not changes or changes[-1][1] != level:
            changes.append((t, level))
    return changes


def _high_time(changes: list[tuple[float, int]], a: float, b: float, end: float) -> float:
    total = 0.0
    for i, (t, level) in enumerate(changes):
        until = changes[i + 1][0] if i + 1 < len(changes) else end
        if level:
            total += max(0.0, min(until, b) - max(t, a))
    return total


def _stats(values: list[float]) -> dict[str, Any] | None:
    if not values:
        return None
    return {"count": len(values), "min": round(min(values), 9), "max": round(max(values), 9),
            "mean": round(sum(values) / len(values), 9)}


def describe(signal: str, stats: dict[str, Any]) -> str:
    if stats["frequency_hz"] is not None:
        return f"{signal} {stats['frequency_hz']:g} Hz, duty {stats['duty_cycle'] * 100:.1f} %"
    if stats["level_start"] is None:
        return f"{signal} no data"
    if stats["rising_edges"] + stats["falling_edges"] == 0:
        return f"{signal} {'high' if stats['level_start'] else 'low'}"
    return f"{signal} {stats['rising_edges']} rising, {stats['falling_edges']} falling edge(s)"


def describe_measure(signal: str, m: dict[str, Any]) -> str:
    """One line with the quantities ``m`` holds."""
    parts: list[str] = []
    if "frequency_hz" in m:
        parts.append(f"{m['frequency_hz']:g} Hz" if m["frequency_hz"] is not None else "no period")
    if m.get("period_s"):
        p = m["period_s"]
        parts.append(f"period {_seconds(p['mean'])}" + (
            f" ({_seconds(p['min'])}..{_seconds(p['max'])})" if p["max"] - p["min"] > 1e-9 else ""))
    if m.get("duty_cycle") is not None:
        parts.append(f"duty {m['duty_cycle'] * 100:.1f} %")
    for level, pulse in (m.get("pulse_width_s") or {}).items():
        if pulse:
            parts.append(f"{level} {_seconds(pulse['mean'])}")
    if "rising_edges" in m:
        parts.append(f"{m['rising_edges']} rising, {m['falling_edges']} falling edge(s)")
    if m.get("levels"):
        levels = m["levels"]
        if levels["high_s"] == 0 or levels["low_s"] == 0:
            parts.append("high" if levels["high_s"] else "low")
        else:
            parts.append(f"high {levels['high_fraction'] * 100:.1f} % of the time")
    return f"{signal} " + (", ".join(parts) or "no data")


def _seconds(value: float) -> str:
    for unit, scale in (("s", 1.0), ("ms", 1e-3), ("µs", 1e-6)):
        if abs(value) >= scale:
            return f"{value / scale:.4g} {unit}"
    return f"{value / 1e-9:.4g} ns"
