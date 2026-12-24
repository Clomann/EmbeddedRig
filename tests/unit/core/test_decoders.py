"""Protocol decoders on generated waveforms: what the bench's analyzers can't send them.

Each test encodes known traffic as a line's changes, the way a capture holds it, and checks
that the decoder reads it back with the right times, and flags what was broken on purpose."""

from __future__ import annotations

import pytest

from embedmcp.core.decoders import Line, build
from embedmcp.core.errors import InvalidArgument


def line(levels: list[tuple[float, int]], end: float) -> Line:
    """A Line from (time, level) steps; repeated levels are merged as in a capture."""
    changes: list[tuple[float, int]] = []
    for t, level in sorted(levels, key=lambda s: s[0]):
        if changes and changes[-1][0] == t:
            changes[-1] = (t, level)
        elif not changes or changes[-1][1] != level:
            changes.append((t, level))
    return Line(changes, end)


def decode(spec: dict, **lines: Line) -> dict:
    decoder = build([spec])[0]
    return decoder.run({s: lines[s] for s in decoder.signals.values()}, max_frames=1000)


# -- UART -------------------------------------------------------------------------------
def uart_wave(data: bytes, baud: float, bits: int = 8, parity: str = "none", stop: int = 1,
              msb_first: bool = False, inverted: bool = False, gap_bits: int = 3,
              broken: dict[int, int] | None = None) -> Line:
    """``data`` as UART frames with ``gap_bits`` of idle between them. ``broken`` sets the
    level of some bits of the whole stream (by index) to make errors."""
    stream: list[int] = [1] * gap_bits
    for byte in data:
        payload = [(byte >> k) & 1 for k in range(bits)]
        if msb_first:
            payload.reverse()
        frame = [0, *payload]
        if parity != "none":
            frame.append((sum(payload) + (parity == "odd")) % 2)
        stream += frame + [1] * stop + [1] * gap_bits
    for index, level in (broken or {}).items():
        stream[index] = level
    bit = 1 / baud
    levels = [(i * bit, level ^ inverted) for i, level in enumerate(stream)]
    return line(levels, len(stream) * bit)


@pytest.mark.parametrize("options", [
    {},
    {"bits": 7, "parity": "even", "stop_bits": 2},
    {"parity": "odd", "msb_first": True, "inverted": True},
])
def test_uart_reads_back_what_was_sent(options):
    baud = 115200
    stop = int(options.get("stop_bits", 1))
    tx = uart_wave(b"hello\r\n", baud, options.get("bits", 8), options.get("parity", "none"), stop,
                   options.get("msb_first", False), options.get("inverted", False))
    rx = uart_wave(b"ok", baud, options.get("bits", 8), options.get("parity", "none"), stop,
                   options.get("msb_first", False), options.get("inverted", False), gap_bits=20)
    out = decode({"protocol": "uart", "tx": "TX", "rx": "RX", "baud": baud, **options}, TX=tx, RX=rx)
    assert out["text"] == {"TX": "hello\r\n", "RX": "ok"} and out["errors"] == 0
    bit = 1 / baud
    first = out["frames"][0]
    frame_bits = 1 + options.get("bits", 8) + (options.get("parity", "none") != "none") + stop
    assert first == {"t": round(3 * bit, 9), "end": round((3 + frame_bits) * bit, 9), "signal": "TX",
                     "value": ord("h")}
    assert [f["t"] for f in out["frames"]] == sorted(f["t"] for f in out["frames"])  # both lines in order

    # from a transmitter whose clock is 3 % off, read in the middle of each bit
    for skew in (1.03, 1 / 1.03):
        tx = uart_wave(b"hello\r\n", baud * skew, options.get("bits", 8), options.get("parity", "none"), stop,
                       options.get("msb_first", False), options.get("inverted", False))
        out = decode({"protocol": "uart", "tx": "TX", "baud": baud, **options}, TX=tx)
        assert out["text"] == {"TX": "hello\r\n"} and out["errors"] == 0, skew


def test_uart_flags_broken_frames_and_reads_on():
    # after 3 idle bits, bit 3 + 9 of the stream is the parity bit of 'a' (8E1), or its stop bit
    # (8N1); a dip shorter than half a bit in the idle bits after 'a' (8N1) is no start bit
    baud = 9600
    wave = uart_wave(b"abc", baud, parity="even", broken={3 + 9: 0 if ord("a").bit_count() % 2 else 1})
    out = decode({"protocol": "uart", "rx": "RX", "baud": baud, "parity": "even"}, RX=wave)
    assert [f.get("error") for f in out["frames"]] == ["parity", None, None]
    assert out["text"] == {"RX": "bc"}

    wave = uart_wave(b"abc", baud, broken={3 + 9: 0})  # 8N1: the stop bit of 'a'
    out = decode({"protocol": "uart", "rx": "RX", "baud": baud}, RX=wave)
    assert [f.get("error") for f in out["frames"]] == ["framing", None, None]

    clean, idle_after_a = uart_wave(b"abc", baud), (3 + 10 + 1) / baud
    dip = [(idle_after_a + 0.25 / baud, 0), (idle_after_a + 0.33 / baud, 1)]
    glitch = line([*zip(clean.times, clean.levels), *dip], clean.end)
    assert decode({"protocol": "uart", "rx": "RX", "baud": baud}, RX=glitch)["text"] == {"RX": "abc"}


# -- SPI --------------------------------------------------------------------------------
def spi_wave(transfers: list[tuple[list[int], list[int]]], mode: int, bits: int = 8, period: float = 1e-6,
             msb_first: bool = True) -> dict[str, Line]:
    """CS low around each transfer of (MOSI words, MISO words). Data changes on the edge that
    doesn't sample: with CPHA 0 at the trailing edge before (CS for the first bit), with CPHA 1
    just after the leading edge, so a decoder reading the wrong edge gets other bits."""
    cpol, cpha = mode >> 1, mode & 1
    clk, mosi, miso, cs = [(0.0, cpol)], [(0.0, 0)], [(0.0, 1)], [(0.0, 1)]
    t = period
    for out_words, in_words in transfers:
        cs.append((t, 0))
        first, t = t, t + period / 2
        for out_word, in_word in zip(out_words, in_words):
            order = range(bits - 1, -1, -1) if msb_first else range(bits)
            for k in order:
                lead, trail = t + period / 4, t + 3 * period / 4
                change = lead + period / 8 if cpha else max(first, t - period / 4)
                mosi.append((change, (out_word >> k) & 1))
                miso.append((change, (in_word >> k) & 1))
                clk += [(lead, 1 - cpol), (trail, cpol)]
                t += period
        t += period / 2
        cs.append((t, 1))
        t += 2 * period
    end = t + period
    return {"CLK": line(clk, end), "MOSI": line(mosi, end), "MISO": line(miso, end), "CS": line(cs, end)}


SPI = {"protocol": "spi", "clk": "CLK", "mosi": "MOSI", "miso": "MISO", "cs": "CS"}


@pytest.mark.parametrize("mode", [0, 1, 2, 3])
def test_spi_reads_each_transfer_in_every_mode(mode):
    transfers = [([0x9F, 0x00, 0x00, 0x00], [0xFF, 0xEF, 0x40, 0x18]), ([0x05, 0x00], [0xFF, 0x02])]
    lines = spi_wave(transfers, mode)
    out = decode({**SPI, "mode": mode}, **lines)
    assert [f["data"] for f in out["frames"]] == [{"MOSI": o, "MISO": i} for o, i in transfers]
    assert out["errors"] == 0
    # a transfer lasts while CS is low
    cs = lines["CS"]
    assert [(f["t"], f["end"]) for f in out["frames"]] == [
        (round(cs.times[1], 9), round(cs.times[2], 9)), (round(cs.times[3], 9), round(cs.times[4], 9))]
    # the wrong mode reads other bits
    wrong = decode({**SPI, "mode": mode ^ 1}, **lines)
    assert [f["data"] for f in wrong["frames"]] != [f["data"] for f in out["frames"]]


def test_spi_words_lsb_first_without_chip_select_and_left_over_bits():
    lines = spi_wave([([0x1234, 0xABCD], [0, 0])], mode=0, bits=16, msb_first=False)
    no_cs = {k: v for k, v in SPI.items() if k not in ("cs", "miso")}
    out = decode({**no_cs, "bits": 16, "msb_first": False}, **lines)
    assert [f["data"] for f in out["frames"]] == [{"MOSI": [0x1234]}, {"MOSI": [0xABCD]}]

    # a 12-bit word read as 8-bit words: four bits are left over
    lines = spi_wave([([0x0F], [0x00])], mode=0, bits=12)
    out = decode(SPI, **lines)
    assert out["frames"][0]["error"] == "4 bit(s) left over" and out["frames"][0]["data"]["MOSI"] == [0x00]


def test_decoder_specs_are_checked():
    for spec in ({"protocol": "usb"}, {"protocol": "uart"}, {"protocol": "uart", "rx": "RX", "parity": "mark"},
                 {"protocol": "spi", "clk": "CLK"}, {"protocol": "spi", "clk": "CLK", "mosi": "M", "mode": 4},
                 {"protocol": "uart", "rx": "RX", "baud": True}, {"protocol": "uart", "rx": 3}):
        with pytest.raises(InvalidArgument):
            build([spec])
    two = build([{"protocol": "uart", "rx": "A"}, {"protocol": "uart", "rx": "B", "baud": "9600"}])
    assert [d.name for d in two] == ["uart", "uart-2"] and two[1].options["baud"] == 9600


# -- I2C --------------------------------------------------------------------------------
def i2c_wave(segments: list[tuple[int, int, list[int], list[bool]]], period: float = 10e-6,
             cut_at: float | None = None) -> dict[str, Line]:
    """(address, read bit, data, acks) after a start, a repeated start between segments, a
    stop at the end; ``cut_at`` ends the capture there."""
    q = period / 4
    scl, sda = [(0.0, 1)], [(0.0, 1)]
    t = period
    for i, (address, read, data, acks) in enumerate(segments):
        if i:  # repeated start: release SDA, raise SCL, then SDA falls while SCL is high
            sda.append((t, 1))
            scl.append((t + q, 1))
            t += 2 * q
        sda.append((t, 0))
        scl.append((t + 2 * q, 0))
        t += 3 * q
        for byte, ack in zip([address << 1 | read, *data], acks):
            for bit in [*((byte >> k) & 1 for k in range(7, -1, -1)), 0 if ack else 1]:
                sda.append((t, bit))
                scl += [(t + q, 1), (t + 3 * q, 0)]
                t += period
    sda.append((t, 0))  # stop: SDA rises while SCL is high
    scl.append((t + q, 1))
    sda.append((t + 2 * q, 1))
    end = cut_at or t + period
    return {name: line([s for s in steps if s[0] <= end], end) for name, steps in (("SCL", scl), ("SDA", sda))}


I2C = {"protocol": "i2c", "scl": "SCL", "sda": "SDA"}


def test_i2c_reads_a_register_with_a_repeated_start():
    write = (0x50, 0, [0x00, 0x10], [True, True, True])
    read = (0x50, 1, [0xAB, 0xCD], [True, True, False])  # the master NAKs the last byte
    out = decode(I2C, **i2c_wave([write, read]))
    frames = out["frames"]
    assert [{k: f[k] for k in ("address", "rw", "data", "ack")} for f in frames] == [
        {"address": 0x50, "rw": "write", "data": [0x00, 0x10], "ack": [True, True, True]},
        {"address": 0x50, "rw": "read", "data": [0xAB, 0xCD], "ack": [True, True, False]},
    ]
    assert out["errors"] == 0 and frames[0]["end"] < frames[1]["t"] + 1e-9 and frames[0]["t"] == 10e-6


def test_i2c_reports_a_nak_and_a_transfer_the_capture_cuts():
    out = decode(I2C, **i2c_wave([(0x3C, 0, [], [False])]))
    assert [(f["address"], f["ack"], f.get("error")) for f in out["frames"]] == [(0x3C, [False], None)]

    lines = i2c_wave([(0x50, 0, [0x01, 0x02, 0x03], [True] * 4)], cut_at=10e-6 + 30 * 10e-6)
    decoder = build([I2C])[0]
    out = decoder.run(lines, max_frames=10)
    frame = out["frames"][0]
    assert frame["data"] == [0x01, 0x02] and frame["partial"] and "error" not in frame
    assert decoder.describe(out) == "i2c 1 frame(s)"  # the summary names no cut frame as the first
