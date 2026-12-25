"""What every protocol decoder builds on: a signal's levels over time, and the decoder interface."""

from __future__ import annotations

from abc import ABC, abstractmethod
from bisect import bisect_left, bisect_right
from typing import Any, ClassVar

from embeddedrig.core.errors import InvalidArgument

EPS = 1e-10  # below the captures' nanosecond resolution


class Line:
    """One signal between ``start`` and ``end``: its level at ``start``, then each change.

    A change at time t is the level from t on, as in a capture: ``level(t)`` already sees it.
    """

    def __init__(self, changes: list[tuple[float, int]], end: float) -> None:
        self.times = [t for t, _ in changes]
        self.levels = [level for _, level in changes]
        self.start, self.end = self.times[0], end

    def level(self, t: float) -> int:
        return self.levels[max(bisect_right(self.times, t + EPS) - 1, 0)]

    def level_before(self, t: float) -> int:
        return self.levels[max(bisect_left(self.times, t - EPS) - 1, 0)]

    def edges(self) -> list[tuple[float, int]]:
        """(time, new level) of each change."""
        return list(zip(self.times[1:], self.levels[1:]))

    def next_edge(self, after: float, to: int | None = None) -> float | None:
        """The first change after ``after`` (to level ``to``)."""
        for i in range(bisect_right(self.times, after + EPS), len(self.times)):
            if to is None or self.levels[i] == to:
                return self.times[i]
        return None


class Decoder(ABC):
    """A protocol decoder on captured signals. Subclasses declare their signal ``ROLES`` (each
    tuple in ``REQUIRED`` needs one of its roles) and ``OPTIONS`` with defaults; ``CHOICES``
    limits an option to some values."""

    PROTOCOL: ClassVar[str]
    ROLES: ClassVar[tuple[str, ...]]
    REQUIRED: ClassVar[tuple[tuple[str, ...], ...]]
    OPTIONS: ClassVar[dict[str, Any]] = {}
    CHOICES: ClassVar[dict[str, tuple[Any, ...]]] = {}

    def __init__(self, name: str, signals: dict[str, str], options: dict[str, Any]) -> None:
        self.name, self.signals, self.options = name, signals, options

    @classmethod
    def from_spec(cls, name: str, spec: dict[str, Any]) -> Decoder:
        """``spec``: roles mapped to signal names and options, e.g. ``{"rx": "UART_TX", "baud": 9600}``."""
        signals = {role: spec[role] for role in cls.ROLES if role in spec}
        unknown = sorted(set(spec) - set(signals) - set(cls.OPTIONS))
        if unknown:
            raise InvalidArgument(f"{cls.PROTOCOL} decoder: unknown key '{unknown[0]}'",
                                  available=[*cls.ROLES, *cls.OPTIONS])
        for group in cls.REQUIRED:
            if not any(role in signals for role in group):
                raise InvalidArgument(f"{cls.PROTOCOL} decoder needs a signal for {' or '.join(group)}")
        for role, signal in signals.items():
            if not isinstance(signal, str) or not signal:
                raise InvalidArgument(f"{cls.PROTOCOL} decoder: {role} must be a signal name")
        options = {key: _coerce(cls.PROTOCOL, key, spec.get(key, default), default)
                   for key, default in cls.OPTIONS.items()}
        for key, allowed in cls.CHOICES.items():
            if options[key] not in allowed:
                raise InvalidArgument(f"{cls.PROTOCOL} decoder: {key} must be one of "
                                      f"{', '.join(map(str, allowed))}", available=list(allowed))
        decoder = cls(name, signals, options)
        decoder.check()
        return decoder

    def check(self) -> None:
        """Reject options that don't fit together (``InvalidArgument``)."""

    def run(self, lines: dict[str, Line], max_frames: int) -> dict[str, Any]:
        """Decode the lines (by signal name) into frames; the first ``max_frames`` of them."""
        frames = self.decode({role: lines[signal] for role, signal in self.signals.items()})
        return {
            "protocol": self.PROTOCOL,
            "signals": self.signals,
            "options": self.options,
            "count": len(frames),
            "errors": sum(1 for f in frames if f.get("error")),
            "frames": frames[:max_frames],
            "truncated": max(0, len(frames) - max_frames),
            **self.extra(frames),
        }

    @abstractmethod
    def decode(self, lines: dict[str, Line]) -> list[dict[str, Any]]:
        """Frames in time order, each with ``t`` and ``end`` (seconds, as in the capture),
        ``error`` where something was wrong and ``partial`` where the capture began or ended
        in it; values from a line are keyed by its signal name."""

    def extra(self, frames: list[dict[str, Any]]) -> dict[str, Any]:
        """More fields for the result, e.g. the text a UART sent."""
        return {}

    def describe(self, result: dict[str, Any]) -> str:
        """One line for the summary."""
        errors = f", {result['errors']} with errors" if result["errors"] else ""
        return f"{self.name} {result['count']} frame(s){errors}"


def _coerce(protocol: str, key: str, value: Any, default: Any) -> Any:
    """``value`` as the type of ``default``; booleans are no numbers, numbers no booleans."""
    kind = type(default)
    if kind is bool and isinstance(value, str) and value.lower() in ("true", "false"):
        return value.lower() == "true"
    if kind is str or (kind is bool and isinstance(value, bool)):
        return kind(value)
    if kind is not bool and not isinstance(value, bool):
        try:
            number = float(value)
            if kind is float:
                return number
            if number == int(number):
                return int(number)
        except (TypeError, ValueError, OverflowError):
            pass
    expected = {bool: "true or false", int: "an integer", float: "a number"}[kind]
    raise InvalidArgument(f"{protocol} decoder: {key} must be {expected}, got {value!r}")


def first_complete(result: dict[str, Any]) -> dict[str, Any] | None:
    """The first frame of a decoder's result that is neither broken nor cut by the capture."""
    return next((f for f in result["frames"] if not f.get("error") and not f.get("partial")), None)


def hex_bytes(values: list[int], limit: int = 16) -> str:
    text = " ".join(f"{v:02x}" for v in values[:limit])
    return text + (" ..." if len(values) > limit else "")
