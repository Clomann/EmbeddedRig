"""SPI: a clock, MOSI and/or MISO, optionally a chip select."""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from typing import Any, ClassVar

from embedmcp.core.decoders.base import EPS, Decoder, Line, hex_bytes
from embedmcp.core.errors import InvalidArgument


class Spi(Decoder):
    """Data lines are read at the clock edges ``mode`` (0-3: CPOL, CPHA) samples on, ``bits``
    to a word (MSB first unless ``msb_first`` is false). With ``cs`` (active low unless
    ``cs_active_high``), a frame is one transfer while it is active, with the words of each data
    line; without it, a frame is one word. A transfer the capture cuts is ``partial``."""

    PROTOCOL = "spi"
    ROLES = ("clk", "mosi", "miso", "cs")
    REQUIRED = (("clk",), ("mosi", "miso"))
    OPTIONS: ClassVar[dict[str, Any]] = {"mode": 0, "bits": 8, "msb_first": True, "cs_active_high": False}
    CHOICES: ClassVar[dict[str, tuple[Any, ...]]] = {"mode": (0, 1, 2, 3)}

    def check(self) -> None:
        if not 1 <= self.options["bits"] <= 64:
            raise InvalidArgument("spi decoder: bits must be 1 to 64")

    def decode(self, lines: dict[str, Line]) -> list[dict[str, Any]]:
        o = self.options
        cpol, cpha = o["mode"] >> 1, o["mode"] & 1
        sample_level = 1 if cpol == cpha else 0  # modes 0 and 3 sample on rising edges
        clk = lines["clk"]
        edges = [t for t, level in clk.edges() if level == sample_level]
        data = [(self.signals[role], lines[role]) for role in ("mosi", "miso") if role in lines]
        cs = lines.get("cs")
        frames: list[dict[str, Any]] = []
        for start, end in self._windows(cs, clk):
            ticks = edges[bisect_right(edges, start + EPS) : bisect_left(edges, end - EPS)]
            words: dict[str, list[int]] = {signal: [] for signal, _ in data}
            whole = len(ticks) - len(ticks) % o["bits"]
            for i in range(0, whole, o["bits"]):
                word = ticks[i : i + o["bits"]]
                for signal, line in data:
                    words[signal].append(self._word([line.level(t) for t in word]))
                if cs is None:
                    frames.append({"t": round(word[0], 9), "end": round(word[-1], 9),
                                   "data": {s: w[-1:] for s, w in words.items()}})
            if cs is not None and ticks:
                frame: dict[str, Any] = {"t": round(start, 9), "end": round(end, 9), "data": words}
                if start <= cs.start + EPS or end >= cs.end - EPS:
                    frame["partial"] = True
                elif whole < len(ticks):
                    frame["error"] = f"{len(ticks) - whole} bit(s) left over"
                frames.append(frame)
        return frames

    def _word(self, levels: list[int]) -> int:
        order = levels if self.options["msb_first"] else list(reversed(levels))
        value = 0
        for level in order:
            value = value << 1 | level
        return value

    def _windows(self, cs: Line | None, clk: Line) -> list[tuple[float, float]]:
        """(start, end) of each stretch with the chip select active; the whole capture without one."""
        if cs is None:
            return [(clk.start - 1.0, clk.end + 1.0)]
        active = int(self.options["cs_active_high"])
        changes = list(zip(cs.times, cs.levels))
        windows = []
        for i, (t, level) in enumerate(changes):
            if level == active:
                windows.append((t, changes[i + 1][0] if i + 1 < len(changes) else cs.end))
        return windows

    def describe(self, result: dict[str, Any]) -> str:
        first = next((f for f in result["frames"] if not f.get("error")), None)
        shown = "".join(f", {s} {hex_bytes(w)}" for s, w in first["data"].items()) if first else ""
        return super().describe(result) + (f", first{shown}" if shown else "")
