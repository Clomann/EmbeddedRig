"""GPIO lines on the dummy bench: a ``command`` adapter whose lines are files, as a relay board's or a
microcontroller's command line tool would drive real ones. A file holds the level; a released line has none."""

from __future__ import annotations

import shlex
import shutil

import pytest
import yaml
from helpers import REPO_PROFILES

from embeddedrig.core.lab import Lab
from embeddedrig.frontends.cli.main import main

TARGET = "dummy-device"


@pytest.fixture
def lines(tmp_path):
    folder = tmp_path / "lines"
    folder.mkdir()
    return folder


@pytest.fixture
def profiles(tmp_path, lines):
    root = tmp_path / "profiles"
    shutil.copytree(REPO_PROFILES, root)
    at, log = shlex.quote(str(lines)), shlex.quote(str(tmp_path / "log"))
    bench = yaml.safe_load((root / "benches/dummy.yaml").read_text())
    pins = {"type": "gpio", "backend": "command", "get": f"cat {at}/{{line}}",
            "set": f"echo {{level}} > {at}/{{line}}; echo {{line}}={{level}} >> {log}",
            "release": f"rm {at}/{{line}}; echo {{line}}=z >> {log}"}
    bench["resources"].update(pins=pins, relays={k: v for k, v in pins.items() if k != "release"})
    (root / "benches/dummy.yaml").write_text(yaml.safe_dump(bench))
    target = yaml.safe_load((root / "targets/dummy-device.yaml").read_text())
    target["capabilities"]["gpio"] = {"resource": "pins"}
    target["wiring"].update(BOOT0={"gpio": "pins.4"}, BUTTON={"gpio": "pins.B 1"}, WRONG={"gpio": "relays.1"})
    target["states"]["bootloader"] = [{"gpio.set": {"signal": "BOOT0", "level": "high"}}, "reset.hard"]
    (root / "targets/dummy-device.yaml").write_text(yaml.safe_dump(target))
    target.update(target="relay-device", wiring={"RELAY": {"gpio": "relays.1"}}, states={})
    target["capabilities"] = {"gpio": {"resource": "relays"}}
    (root / "targets/relay-device.yaml").write_text(yaml.safe_dump(target))
    return root


def _log(lines) -> list[str]:
    log = lines.parent / "log"
    return log.read_text().splitlines() if log.exists() else []


def test_pins_by_signal_name(mcp, lab, lines):
    assert mcp("gpio_set", target=TARGET, signal="BOOT0", level="high")["summary"] == f"{TARGET}: BOOT0 driven high"
    assert mcp("gpio_get", target=TARGET, signal="BOOT0")["data"]["level"] == "high"
    pressed = mcp("gpio_set", target=TARGET, signal="BUTTON", level="low", pulse_s=0.05)
    assert pressed["data"]["then"] == "released" and _log(lines) == ["4=1", "B 1=0", "B 1=z"]
    assert mcp("gpio_set", target=TARGET, signal="BOOT0", level="release")["ok"] and not (lines / "4").exists()

    assert mcp("ensure_state", target=TARGET, state="bootloader")["ok"] and (lines / "4").read_text() == "1\n"
    assert mcp("target_release", target=TARGET)["ok"]
    assert not (lines / "4").exists()  # no boot pin stays held after the lease

    for args, code in (({"signal": "PWM_OUT", "level": "low"}, "invalid_argument"),
                       ({"signal": "WRONG", "level": "low"}, "config_error"),
                       ({"signal": "BOOT0", "level": "up"}, "invalid_argument"),
                       ({"signal": "BOOT0", "level": "release", "pulse_s": 1}, "invalid_argument")):
        assert mcp("gpio_set", target=TARGET, **args)["error"]["code"] == code, args
    failed = mcp("gpio_get", target=TARGET, signal="BUTTON")  # cat finds no file
    assert failed["error"]["code"] == "tool_failed" and "No such file" in failed["summary"], failed


def test_an_adapter_that_cant_release_a_line(profiles, env, state_dir, lines, capsys, monkeypatch):
    lab = Lab(profiles, env=env, state_dir=state_dir, holder="test")
    try:
        assert lab.gpio_set("relay-device", "RELAY", "high", 0.05).data["then"] == "low"
        assert _log(lines) == ["1=1", "1=0"]
        assert lab.gpio_set("relay-device", "RELAY", "release").error["code"] == "not_supported"
        lab.gpio_set("relay-device", "RELAY", "high")
    finally:
        lab.close()
    assert (lines / "1").read_text() == "1\n"  # it keeps its level

    for key, value in {**env, "EMBEDDEDRIG_STATE_DIR": str(state_dir)}.items():
        monkeypatch.setenv(key, value)
    assert main(["--profiles", str(profiles), "gpio", "relay-device", "RELAY"]) == 0
    assert "RELAY is high" in capsys.readouterr().out
    assert main(["--profiles", str(profiles), "gpio", "relay-device", "RELAY", "low"]) == 0
    assert (lines / "1").read_text() == "0\n"
