"""Capturing wired signals with the target's logic analyzer through the MCP tools."""

from __future__ import annotations

import csv
from pathlib import Path

import pytest


def test_mode_change_shows_on_the_pwm_signal(mcp, state_dir):
    described = mcp("target_describe", target="dummy-device")["data"]
    assert described["capabilities"]["logic"]["selected"] == "dummy"
    assert described["signals"]["PWM_OUT"]["la"] == "la.ch0"

    def capture(**args):
        result = mcp("signal_capture", target="dummy-device", signals=["PWM_OUT"], **args)
        assert result["ok"], result
        return result

    idle = capture(duration_s=0.02)["data"]["signals"]["PWM_OUT"]
    assert idle["channel"] == 0
    assert idle["frequency_hz"] == pytest.approx(1000, rel=0.01)
    assert idle["duty_cycle"] == pytest.approx(0.1, abs=0.01)

    mcp("device_call", target="dummy-device", op="set_mode", args={"mode": "measure"})
    result = capture(duration_s=0.02)
    assert result["data"]["signals"]["PWM_OUT"]["duty_cycle"] == pytest.approx(0.5, abs=0.01)
    assert "PWM_OUT 1000 Hz, duty 50.0 %" in result["summary"]

    # the samples are a CSV file in the state directory, columns named after the signals
    file = Path(result["data"]["file"])
    assert file.parent == state_dir / "captures" / "dummy-device"
    assert result["artifacts"][0]["media_type"] == "text/csv"
    with file.open() as f:
        rows = list(csv.reader(f))
    assert rows[0] == ["time_s", "PWM_OUT"] and len(rows) > 20

    # a trigger puts the edge at 0 and keeps the time before it
    result = capture(duration_s=0.005, trigger="PWM_OUT", edge="falling", pre_trigger_s=0.0002)
    assert result["data"]["start_s"] == pytest.approx(-0.0002)
    assert result["data"]["trigger"] == {"signal": "PWM_OUT", "edge": "falling"}
    with open(result["data"]["file"]) as f:
        rows = list(csv.reader(f))[1:]
    before = [r for r in rows if float(r[0]) < 0][-1]
    at = next(r for r in rows if float(r[0]) == 0)
    assert (before[1], at[1]) == ("1", "0")

    mcp("device_call", target="dummy-device", op="set_mode", args={"mode": "sleep"})
    result = capture(duration_s=0.02)
    assert result["data"]["signals"]["PWM_OUT"]["rising_edges"] == 0
    assert result["summary"] == "dummy-device: PWM_OUT low"


def test_capture_refuses_what_it_cannot_record(mcp):
    # VDD is wired to the scope only
    result = mcp("signal_capture", target="dummy-device", signals=["VDD"])
    assert result["error"]["code"] == "invalid_argument"
    assert result["error"]["details"]["available"] == ["PWM_OUT"]

    result = mcp("signal_capture", target="dummy-device", signals=["PWM_OUT"], duration_s=0)
    assert result["error"]["code"] == "invalid_argument"


def test_measure_the_pwm_in_each_mode(mcp):
    def measure(**args):
        result = mcp("signal_measure", target="dummy-device", signals=["PWM_OUT"], **args)
        assert result["ok"], result
        return result

    # idle: 1 kHz, 10 %, so a 100 µs pulse every millisecond
    result = measure(duration_s=0.02)
    pwm = result["data"]["signals"]["PWM_OUT"]
    assert pwm["frequency_hz"] == pytest.approx(1000, rel=0.01)
    assert pwm["period_s"]["mean"] == pytest.approx(0.001, rel=0.01) and pwm["period_s"]["count"] == 19
    assert pwm["duty_cycle"] == pytest.approx(0.1, abs=0.01)
    assert pwm["pulse_width_s"]["high"]["min"] == pytest.approx(100e-6, rel=0.01)
    assert pwm["pulse_width_s"]["low"]["max"] == pytest.approx(900e-6, rel=0.01)
    assert pwm["rising_edges"] == 20 and pwm["levels"]["high_fraction"] == pytest.approx(0.1, abs=0.01)
    assert result["artifacts"][0]["media_type"] == "text/csv"

    mcp("device_call", target="dummy-device", op="set_mode", args={"mode": "measure"})
    result = measure(duration_s=0.02, quantities=["frequency", "duty_cycle"])
    assert result["data"]["signals"]["PWM_OUT"] == {
        "frequency_hz": pytest.approx(1000, rel=0.01), "duty_cycle": pytest.approx(0.5, abs=0.01)}
    assert result["summary"] == "dummy-device: PWM_OUT 1000 Hz, duty 50.0 %"

    # the capture again, in a window of it (high from 10 ms to 10.5 ms, and so on), not recorded anew
    file = result["data"]["file"]
    later = measure(capture=file, start_s=0.01025, end_s=0.01225, quantities=["edges", "levels"])
    assert later["artifacts"] == [] and later["data"]["file"] == file
    assert later["data"]["signals"]["PWM_OUT"] == {
        "rising_edges": 2, "falling_edges": 2,
        "levels": {"start": 1, "end": 1, "high_s": pytest.approx(0.001), "low_s": pytest.approx(0.001),
                   "high_fraction": pytest.approx(0.5)}}

    mcp("device_call", target="dummy-device", op="set_mode", args={"mode": "sleep"})
    result = measure(duration_s=0.01)
    pwm = result["data"]["signals"]["PWM_OUT"]
    assert pwm["frequency_hz"] is None and pwm["period_s"] is None and pwm["rising_edges"] == 0
    assert pwm["levels"]["end"] == 0 and result["summary"].endswith("low")
    # its file keeps where the capture ended, though nothing changed
    again = measure(capture=result["data"]["file"], quantities=["levels"])["data"]["signals"]["PWM_OUT"]
    assert again["levels"]["low_s"] == pytest.approx(0.01)

    for args in ({"capture": "signals-missing.csv"},
                 {"capture": file, "start_s": 0.015, "end_s": 0.03}, {"signals": ["VDD"]}):
        failed = mcp("signal_measure", target="dummy-device", **{"signals": ["PWM_OUT"], **args})
        assert failed["error"]["code"] == "invalid_argument", (args, failed)


def test_decode_reads_the_pwm_as_uart(mcp):
    """A 1 kHz, 50 % square wave is 'U' (0x55) after 'U' at 2000 baud: a low start bit, data
    bits from 1 alternating, a high stop bit, and the next start bit right after it."""
    uart = {"protocol": "uart", "rx": "PWM_OUT", "baud": 2000}

    def decode(**args):
        result = mcp("signal_decode", target="dummy-device", **{"decoders": [uart], **args})
        assert result["ok"], result
        return result

    mcp("device_call", target="dummy-device", op="set_mode", args={"mode": "measure"})
    result = decode(duration_s=0.05)
    decoded = result["data"]["decoded"]["uart"]
    assert decoded["text"] == {"PWM_OUT": "U" * 9} and decoded["errors"] == 0
    assert decoded["frames"][0] == {"t": 0.0005, "end": 0.0055, "signal": "PWM_OUT", "value": 0x55}
    assert result["summary"] == "dummy-device: uart 9 frame(s), PWM_OUT 'UUUUUUUUU'"

    # the same capture, from 10 ms on, at most two frames
    again = decode(capture=result["data"]["file"], start_s=0.01, max_frames=2)["data"]["decoded"]["uart"]
    assert (again["count"], len(again["frames"]), again["truncated"]) == (7, 2, 5)

    # 10 % duty is no UART: every frame misses its stop bit
    mcp("device_call", target="dummy-device", op="set_mode", args={"mode": "idle"})
    decoded = decode(duration_s=0.05)["data"]["decoded"]["uart"]
    assert decoded["count"] == decoded["errors"] == 10 and decoded["text"] == {}
    assert {f["error"] for f in decoded["frames"]} == {"framing"}

    for bad in ({"protocol": "usb"}, {**uart, "rx": "VDD"}, {**uart, "baud": "fast"}, {**uart, "speed": 1}):
        failed = mcp("signal_decode", target="dummy-device", decoders=[bad])
        assert failed["error"]["code"] == "invalid_argument", (bad, failed)
