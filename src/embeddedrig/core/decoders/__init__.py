"""Protocol decoders on captured signals.

They run in the core on the samples a ``LogicAnalyzer`` returns, so they work the same with
every analyzer backend and on recorded captures. A decoder is given as a dict: ``protocol``,
its signal roles mapped to wired signal names and its options, e.g. ``{"protocol": "spi",
"clk": "SPI_SCK", "mosi": "SPI_MOSI", "cs": "SPI_CS", "mode": 0}``; ``name`` (default: the
protocol) keys its result.
"""

from __future__ import annotations

from typing import Any

from embeddedrig.core.decoders.base import Decoder, Line
from embeddedrig.core.decoders.can import Can
from embeddedrig.core.decoders.i2c import I2c
from embeddedrig.core.decoders.spi import Spi
from embeddedrig.core.decoders.uart import Uart
from embeddedrig.core.errors import InvalidArgument

DECODERS: dict[str, type[Decoder]] = {d.PROTOCOL: d for d in (Uart, Spi, I2c, Can)}


def build(specs: list[dict[str, Any]]) -> list[Decoder]:
    """Decoders from their specs; ``InvalidArgument`` names what is wrong with one."""
    if not specs:
        raise InvalidArgument("give at least one decoder", available=sorted(DECODERS))
    decoders: list[Decoder] = []
    for spec in specs:
        if not isinstance(spec, dict):
            raise InvalidArgument(f"a decoder is an object with a protocol, got {spec!r}")
        spec = dict(spec)
        protocol = spec.pop("protocol", None)
        cls = DECODERS.get(str(protocol))
        if cls is None:
            raise InvalidArgument(f"unknown protocol '{protocol}'", available=sorted(DECODERS))
        name = str(spec.pop("name", None) or protocol)
        if name in {d.name for d in decoders}:
            name = f"{name}-{len(decoders) + 1}"
        decoders.append(cls.from_spec(name, spec))
    return decoders


def signals_of(decoders: list[Decoder]) -> list[str]:
    """The signals the decoders read, each once, in order."""
    return list(dict.fromkeys(s for d in decoders for s in d.signals.values()))


__all__ = ["DECODERS", "Decoder", "Line", "build", "signals_of"]
