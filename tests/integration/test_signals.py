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
