"""I2C: SCL and SDA."""

from __future__ import annotations

from typing import Any

from embedmcp.core.decoders.base import Decoder, Line, hex_bytes


class I2c(Decoder):
    """A start (SDA falls while SCL is high) begins a frame; a stop (SDA rises while SCL is
    high) or a repeated start ends it. SDA is read at each rising SCL edge, nine bits to a byte:
    eight data bits, MSB first, and the acknowledge (low: ACK). The first byte is the 7-bit
    address and the direction; ``ack`` holds one flag per byte, the address first. A frame the
    capture ends in is ``partial``."""

    PROTOCOL = "i2c"
    ROLES = ("scl", "sda")
    REQUIRED = (("scl",), ("sda",))

    def decode(self, lines: dict[str, Line]) -> list[dict[str, Any]]:
        scl, sda = lines["scl"], lines["sda"]
        frames: list[dict[str, Any]] = []
        frame: dict[str, Any] | None = None
        bits: list[int] = []
        for t in sorted({t for t, _ in scl.edges()} | {t for t, _ in sda.edges()}):
            clock_high = scl.level_before(t) and scl.level(t)
            if clock_high and sda.level_before(t) != sda.level(t):
                if frame is not None:
                    frames += _close(frame, t, bits)
                frame, bits = ({"t": t, "bytes": [], "ack": []}, []) if sda.level(t) == 0 else (None, [])
            elif frame is not None and not scl.level_before(t) and scl.level(t):
                bits.append(sda.level(t))
                if len(bits) == 9:
                    frame["bytes"].append(sum(b << (7 - k) for k, b in enumerate(bits[:8])))
                    frame["ack"].append(bits[8] == 0)
                    bits = []
        if frame is not None:
            frames += _close(frame, None, bits)
        return frames

    def describe(self, result: dict[str, Any]) -> str:
        first = next((f for f in result["frames"] if not f.get("error")), None)
        if first is None:
            return super().describe(result)
        data = f": {hex_bytes(first['data'])}" if first["data"] else ""
        return super().describe(result) + f", first {first['rw']} 0x{first['address']:02x}{data}"


def _close(frame: dict[str, Any], end: float | None, bits: list[int]) -> list[dict[str, Any]]:
    """The frame as reported, once a stop or start ends it (``None``: the capture's end). One
    bit after the last byte is the clock pulse before that stop or start, not data."""
    if not frame["bytes"]:
        return []
    address = frame["bytes"][0]
    out: dict[str, Any] = {
        "t": round(frame["t"], 9),
        "end": round(end, 9) if end is not None else None,
        "address": address >> 1,
        "rw": "read" if address & 1 else "write",
        "data": frame["bytes"][1:],
        "ack": frame["ack"],
    }
    if end is None:
        out["partial"] = True
    elif len(bits) > 1:
        out["error"] = f"{len(bits)} bit(s) left over"
    return [out]
