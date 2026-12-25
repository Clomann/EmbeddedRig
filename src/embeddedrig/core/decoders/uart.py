"""UART (asynchronous serial) on one or two lines, ``rx`` and ``tx``."""

from __future__ import annotations

from typing import Any, ClassVar

from embeddedrig.core.decoders.base import Decoder, Line
from embeddedrig.core.errors import InvalidArgument


class Uart(Decoder):
    """A start bit is an edge away from idle (high, low with ``inverted``) whose level holds
    at its middle; data bits (LSB first unless ``msb_first``), parity and stop bit are read at
    their middles. A stop bit at the wrong level is a framing error; the next start bit is
    looked for once the line is idle again."""

    PROTOCOL = "uart"
    ROLES = ("rx", "tx")
    REQUIRED = (("rx", "tx"),)
    OPTIONS: ClassVar[dict[str, Any]] = {
        "baud": 115200, "bits": 8, "parity": "none", "stop_bits": 1.0, "msb_first": False, "inverted": False,
    }
    CHOICES: ClassVar[dict[str, tuple[Any, ...]]] = {
        "bits": (5, 6, 7, 8, 9), "parity": ("none", "even", "odd"), "stop_bits": (1.0, 1.5, 2.0),
    }

    def check(self) -> None:
        if self.options["baud"] <= 0:
            raise InvalidArgument("uart decoder: baud must be above 0")

    def decode(self, lines: dict[str, Line]) -> list[dict[str, Any]]:
        frames = [f for role in self.ROLES if role in lines for f in self._line(self.signals[role], lines[role])]
        return sorted(frames, key=lambda f: f["t"])

    def _line(self, signal: str, line: Line) -> list[dict[str, Any]]:
        o = self.options
        bit, bits, inverted = 1.0 / o["baud"], o["bits"], int(o["inverted"])
        parity = o["parity"] != "none"
        idle = 1 ^ inverted
        frames: list[dict[str, Any]] = []
        after: float | None = line.start if line.level(line.start) == idle else line.next_edge(line.start, idle)
        while after is not None:
            start = line.next_edge(after, 1 - idle)
            if start is None:
                break
            stop = start + (1.5 + bits + parity) * bit
            if stop > line.end:
                break
            if line.level(start + bit / 2) == idle:  # a glitch, not a start bit
                after = start
                continue
            levels = [line.level(start + (1.5 + k) * bit) ^ inverted for k in range(bits)]
            order = reversed(levels) if o["msb_first"] else levels
            value = sum(level << k for k, level in enumerate(order))
            frame: dict[str, Any] = {
                "t": round(start, 9),
                "end": round(start + (1 + bits + parity + o["stop_bits"]) * bit, 9),
                "signal": signal,
                "value": value,
            }
            if parity:
                ones = sum(levels) + (line.level(start + (1.5 + bits) * bit) ^ inverted)
                if ones % 2 != (o["parity"] == "odd"):
                    frame["error"] = "parity"
            if line.level(stop) == idle:
                after = stop
            else:
                frame["error"] = "framing"
                after = line.next_edge(stop, idle)
            frames.append(frame)
        return frames

    def extra(self, frames: list[dict[str, Any]]) -> dict[str, Any]:
        """``text``: what each line sent, its good frames as Latin-1 characters."""
        text: dict[str, str] = {}
        for f in frames:
            if not f.get("error") and f["value"] < 256:
                text[f["signal"]] = text.get(f["signal"], "") + chr(f["value"])
        return {"text": text}

    def describe(self, result: dict[str, Any]) -> str:
        sent = "".join(f", {signal} {text[:40]!r}" + ("..." if len(text) > 40 else "")
                       for signal, text in result["text"].items())
        return super().describe(result) + sent
