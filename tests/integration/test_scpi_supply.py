"""A bench supply as the dummy target's outlet, against a small simulated instrument that speaks SCPI
over TCP. It knows only what the test needs, and its load draws 0.1 A."""

from __future__ import annotations

import shutil
import socketserver
import threading

import pytest
import yaml
from helpers import REPO_PROFILES

from embeddedrig.frontends.cli.main import main

TARGET = "dummy-device"


class Supply(socketserver.ThreadingTCPServer):
    """Answers questions, logs everything else. ``limit``: volts above it are refused."""

    daemon_threads = allow_reuse_address = True
    limit = 5.0

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), _Handler)
        self.volts, self.on, self.error, self.log = 12.0, False, '0,"No error"', []
        threading.Thread(target=self.serve_forever, daemon=True).start()

    def line(self, text: str) -> str | None:
        if text == "SYST:ERR?":
            error, self.error = self.error, '0,"No error"'
            return error
        amps = 0.1 if self.on else 0.0
        answers = {"*IDN?": "ACME,PSU,1,1.0", "OUTP?": str(int(self.on)), "MEAS:CURR?": f"{amps:.3E}",
                   "MEAS:VOLT?": f"{self.volts if self.on else 0.0:.3f}"}
        if text in answers:
            return answers[text]
        self.log.append(text)
        if text.startswith("VOLT "):
            if float(text[5:]) > self.limit:
                self.error = '-222,"Data out of range"'
            else:
                self.volts = float(text[5:])
        elif text.startswith("OUTP "):
            self.on = text == "OUTP ON"
        return None


class _Handler(socketserver.StreamRequestHandler):
    def handle(self) -> None:
        for raw in self.rfile:
            if (answer := self.server.line(raw.decode().strip())) is not None:
                self.wfile.write(answer.encode() + b"\n")


@pytest.fixture
def supply():
    with Supply() as server:
        yield server
        server.shutdown()


@pytest.fixture
def psu():
    """The supply's settings in the bench profile; a test overrides them."""
    return {"voltage": 3.3, "current": 0.5, "select": "INST:NSEL 1"}


@pytest.fixture
def profiles(tmp_path, supply, psu):
    root = tmp_path / "profiles"
    shutil.copytree(REPO_PROFILES, root)
    bench = yaml.safe_load((root / "benches/dummy.yaml").read_text())
    bench["resources"]["psu"] = {"type": "power_switch", "backend": "scpi", "host": "127.0.0.1",
                                 "port": supply.server_address[1], **psu}
    (root / "benches/dummy.yaml").write_text(yaml.safe_dump(bench))
    target = yaml.safe_load((root / "targets/dummy-device.yaml").read_text())
    target["capabilities"]["power"] = {"resource": "psu"}
    (root / "targets/dummy-device.yaml").write_text(yaml.safe_dump(target))
    return root


def test_a_supply_switches_and_measures(mcp, lab, supply, profiles, env, state_dir, monkeypatch, capsys):
    assert mcp("bench_status")["data"]["benches"]["dummy"]["psu"]["status"] == "ok" and supply.log == []
    on = mcp("power", target=TARGET, action="on")
    assert on["ok"] and on["data"]["state"] == "on", on
    # the profile's voltage before the output, not the 12 V left at the front panel
    assert [c for c in supply.log if not c.startswith("INST")] == ["VOLT 3.3", "CURR 0.5", "OUTP ON"]
    once = mcp("power_measure", target=TARGET)
    assert once["summary"] == f"{TARGET}: 3.3 V, 0.1 A" and once["data"]["watts"]["mean"] == pytest.approx(0.33)
    longer = mcp("power_measure", target=TARGET, duration_s=0.2)["data"]
    assert longer["readings"] > 1 and longer["amps"] == pytest.approx({"mean": 0.1, "min": 0.1, "max": 0.1})
    assert mcp("power", target=TARGET, action="cycle", off_time_s=0.05)["ok"] and supply.on
    assert mcp("power", target=TARGET, action="off")["data"]["state"] == "off" and not supply.on

    assert mcp("target_release", target=TARGET)["ok"]
    for key, value in {**env, "EMBEDDEDRIG_STATE_DIR": str(state_dir)}.items():
        monkeypatch.setenv(key, value)
    assert main(["--profiles", str(profiles), "power", TARGET, "measure"]) == 0
    assert "0 V, 0 A" in capsys.readouterr().out


@pytest.mark.parametrize("psu", [{"voltage": 24}])
def test_a_refused_voltage_never_reaches_the_target(mcp, supply):
    refused = mcp("power", target=TARGET, action="on")
    assert refused["error"]["code"] == "tool_failed" and "refused 'VOLT 24'" in refused["summary"], refused
    assert not supply.on and "OUTP ON" not in supply.log


@pytest.mark.parametrize("psu", [{"volatge": 3.3}])
def test_a_mistyped_voltage_is_refused(mcp, supply):
    """It would switch on with the 12 V somebody left at the front panel."""
    refused = mcp("power", target=TARGET, action="on")
    assert not refused["ok"] and "doesn't know 'volatge'" in str(refused), refused
    assert not supply.on and supply.log == []


def test_a_supply_that_is_away(mcp, supply):
    supply.shutdown()
    supply.server_close()
    assert mcp("power", target=TARGET, action="on")["error"]["code"] == "resource_unavailable"
    assert mcp("bench_status")["data"]["benches"]["dummy"]["psu"]["status"] == "unavailable"
