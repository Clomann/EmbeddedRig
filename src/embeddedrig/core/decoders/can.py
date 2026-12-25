"""Classic CAN (2.0A and 2.0B) on the logic level of one line, e.g. a transceiver's RX pin."""

from __future__ import annotations

from typing import Any, ClassVar

from embeddedrig.core.decoders.base import Decoder, Line, first_complete, hex_bytes
from embeddedrig.core.errors import InvalidArgument

IDLE_BITS = 7  # recessive bits before a start of frame: the end of frame, or an idle bus


class _Error(Exception):
    pass


class _End(Exception):
    """The capture ends before the frame does."""


class Can(Decoder):
    """A frame starts with a dominant (low unless ``inverted``) edge after at least seven
    recessive bits (the end of a frame, or an idle bus; the capture's start counts as recessive
    since then). Bits are read at ``sample_point`` of each bit time, resynchronised on each
    recessive-to-dominant edge; stuff bits are removed up to the CRC, which is checked.
    Frames: ``id``, ``extended``, ``rtr``, ``dlc``, ``data``, ``ack`` (a receiver drove the
    ACK slot); ``error`` is ``stuff``, ``crc`` or ``form`` (a fixed bit had the wrong level);
    ``partial`` if the capture ends in the frame."""

    PROTOCOL = "can"
    ROLES = ("rx",)
    REQUIRED = (("rx",),)
    OPTIONS: ClassVar[dict[str, Any]] = {"bitrate": 500000, "sample_point": 0.75, "inverted": False}

    def check(self) -> None:
        if self.options["bitrate"] <= 0:
            raise InvalidArgument("can decoder: bitrate must be above 0")
        if not 0.1 <= self.options["sample_point"] <= 0.9:
            raise InvalidArgument("can decoder: sample_point must be 0.1 to 0.9")

    def decode(self, lines: dict[str, Line]) -> list[dict[str, Any]]:
        line = lines["rx"]
        bit = 1.0 / self.options["bitrate"]
        dominant = int(self.options["inverted"])
        frames: list[dict[str, Any]] = []
        resume = line.start
        for i in range(1, len(line.times)):
            sof, idle = line.times[i], line.times[i] - line.times[i - 1]
            if line.levels[i] != dominant or sof < resume or idle < (IDLE_BITS - 0.5) * bit:
                continue
            reader = _Reader(line, sof, bit, self.options["sample_point"], dominant)
            fields = _frame(reader)
            frames.append({"t": round(sof, 9), "end": round(min(reader.pos, line.end), 9), **fields})
            if fields.get("partial"):
                break
            resume = reader.pos
        return frames

    def describe(self, result: dict[str, Any]) -> str:
        first = first_complete(result)
        if first is None:
            return super().describe(result)
        width = 8 if first["extended"] else 3
        data = "remote" if first["rtr"] else (hex_bytes(first["data"]) or "no data")
        return super().describe(result) + f", first 0x{first['id']:0{width}x} [{first['dlc']}] {data}"


class _Reader:
    """Bits of one frame from its start: read at the sample point, with stuff bits removed while
    ``stuffing``. ``pos`` is where the next bit begins."""

    def __init__(self, line: Line, sof: float, bit: float, sample_point: float, dominant: int) -> None:
        self.line, self.bit, self.sp, self.dominant = line, bit, sample_point, dominant
        self.pos = sof
        self.stuffing = True
        self.run_level, self.run = -1, 0

    def raw(self) -> int:
        """The next bit on the line, 1 recessive and 0 dominant."""
        edge = self.line.next_edge(self.pos - self.bit / 2, self.dominant)
        if edge is not None and edge < self.pos + self.bit / 2:
            self.pos = edge
        at = self.pos + self.sp * self.bit
        if at > self.line.end:
            raise _End
        self.pos += self.bit
        return int(self.line.level(at) != self.dominant)

    def next(self) -> int:
        self.unstuff()
        level = self.raw()
        if self.stuffing:
            self.run = self.run + 1 if level == self.run_level else 1
            self.run_level = level
        return level

    def unstuff(self) -> None:
        """Skip the stuff bit that follows five equal bits."""
        if self.stuffing and self.run == 5:
            stuff = self.raw()
            if stuff == self.run_level:
                raise _Error("stuff")
            self.run_level, self.run = stuff, 1

    def field(self, n: int, crc: list[int] | None = None) -> int:
        value = 0
        for _ in range(n):
            level = self.next()
            if crc is not None:
                crc.append(level)
            value = value << 1 | level
        return value


def _frame(r: _Reader) -> dict[str, Any]:
    """The fields of one frame; on an error, or where the capture ends, the fields read so far."""
    out: dict[str, Any] = {}
    bits: list[int] = []
    try:
        r.field(1, bits)  # start of frame
        ident = r.field(11, bits)
        rtr = r.field(1, bits)  # SRR in an extended frame
        extended = bool(r.field(1, bits))
        out.update(id=ident, extended=extended)
        if extended:
            ident = ident << 18 | r.field(18, bits)
            out["id"] = ident
            rtr = r.field(1, bits)
            r.field(2, bits)  # r1, r0
        else:
            r.field(1, bits)  # r0
        out["rtr"] = bool(rtr)
        out["dlc"] = dlc = r.field(4, bits)
        out["data"] = data = []
        for _ in range(0 if rtr else min(dlc, 8)):
            data.append(r.field(8, bits))
        crc = r.field(15)
        r.unstuff()  # five equal bits at the end of the CRC are followed by a stuff bit too
        r.stuffing = False
        delimiter = r.next()
        out["ack"] = r.next() == 0
        fixed = [delimiter, *(r.next() for _ in range(8))]  # CRC and ACK delimiters, end of frame
        if crc != crc15(bits):
            out["error"] = "crc"
        elif not all(fixed):
            out["error"] = "form"
    except _Error as exc:
        out["error"] = str(exc)
    except _End:
        out["partial"] = True
    return out


def crc15(bits: list[int]) -> int:
    """CAN's CRC-15 (polynomial 0x4599) over the bits from the start of frame to the data."""
    crc = 0
    for level in bits:
        feedback = level ^ (crc >> 14)
        crc = (crc << 1) & 0x7FFF
        if feedback:
            crc ^= 0x4599
    return crc
