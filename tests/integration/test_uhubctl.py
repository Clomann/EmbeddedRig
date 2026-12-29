"""The uhubctl backend against a fake uhubctl that prints what the real one does. The outlet is
port 3 of a managed USB3 hub, which uhubctl sees as two virtual hubs (USB2 and USB3) and
switches on both."""

from __future__ import annotations

import json
import os
import shutil

import pytest
import yaml
from helpers import REPO_PROFILES

from embeddedrig.testing.fake_uhubctl import install_fake_uhubctl

OUTLETS = {
    "hub-port": {"location": "1-1", "port": 3},
    "hub-port-9": {"location": "1-1", "port": 9},  # the hub has 4
    "gone-hub": {"location": "3-1", "port": 1},  # no hub there
}


@pytest.fixture
def hub(tmp_path, monkeypatch):
    bindir = install_fake_uhubctl(tmp_path / "bin")
    monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}{os.environ['PATH']}")
    return bindir


@pytest.fixture
def profiles(tmp_path, hub):
    """The repo profiles plus a target per outlet on the dummy bench; ``host-hub-port`` runs
    its uhubctl through a wrapper off ``PATH``, as one that switches on the host would."""
    root = tmp_path / "profiles"
    shutil.copytree(REPO_PROFILES, root)
    wrapper = tmp_path / "host" / "uhubctl-on-host"
    wrapper.parent.mkdir()
    wrapper.write_text(f'#!/bin/sh\nexec "{hub / "uhubctl"}" "$@"\n')
    wrapper.chmod(0o755)
    bench_path = root / "benches" / "dummy.yaml"
    bench = yaml.safe_load(bench_path.read_text())
    outlets = {**OUTLETS, "host-hub-port": {"location": "1-1", "port": 2, "exe": str(wrapper)},
               "no-host": {"location": "1-1", "port": 2, "exe": str(wrapper.parent / "missing")}}
    for name, address in outlets.items():
        bench["resources"][name] = {"type": "power_switch", "backend": "uhubctl", **address}
        doc = {"target": name, "board": "dummy-board", "bench": "dummy", "capabilities": {"power": {"resource": name}}}
        (root / "targets" / f"{name}.yaml").write_text(yaml.safe_dump(doc))
    bench_path.write_text(yaml.safe_dump(bench))
    return root


def _calls(hub) -> list[list[str]]:
    return [json.loads(line) for line in (hub / "calls.jsonl").read_text().splitlines()]


def _off(hub) -> dict[str, list[int]]:
    return json.loads((hub / "uhubctl-state.json").read_text())["off"]


def test_power_through_a_managed_usb_hub(lab, hub, monkeypatch):
    power = lab.describe_target("hub-port").data["capabilities"]["power"]
    assert (power["selected"], power["source"]) == ("uhubctl", "resource")
    status = lab.bench_status("dummy").data["benches"]["dummy"]
    assert status["hub-port"]["status"] == "ok"
    assert status["hub-port-9"]["status"] == "unavailable" and "no port 9" in status["hub-port-9"]["detail"]
    assert "No compatible devices detected at location 3-1" in status["gone-hub"]["detail"]
    assert sorted(_calls(hub)) == [["-l", "1-1", "-p", "2"], ["-l", "1-1", "-p", "3"], ["-l", "1-1", "-p", "9"],
                                   ["-l", "3-1", "-p", "1"]]  # the ports' status only, nothing switched
    (hub / "calls.jsonl").unlink()

    off = lab.power("hub-port", "off")
    assert off.ok and off.data["state"] == "off", off.summary
    assert _off(hub) == {"1-1": [3], "2-1": [3]}  # both halves of the USB3 hub
    on = lab.power("hub-port", "on")
    assert on.ok and on.data["state"] == "on" and _off(hub) == {"1-1": [], "2-1": []}
    cycled = lab.power("hub-port", "cycle", off_time_s=0.2)
    assert cycled.ok and cycled.data["state"] == "on" and cycled.data["duration_s"] >= 0.2

    port = ["-l", "1-1", "-p", "3"]
    assert _calls(hub) == [
        [*port, "-a", "off"], port, [*port, "-a", "on"], port, [*port, "-a", "cycle", "-d", "0.2"], port,
    ]

    wrong = lab.power("hub-port-9", "off")
    assert wrong.error["code"] == "tool_failed" and "no port 9 on the hub at 1-1" in wrong.summary
    gone = lab.power("gone-hub", "on")
    assert gone.error["code"] == "tool_failed"
    assert "uhubctl failed: No compatible devices detected at location 3-1!" in gone.summary

    monkeypatch.setenv("PATH", os.defpath)
    power = lab.describe_target("hub-port").data["capabilities"]["power"]
    assert power["selected"] is None and "executable 'uhubctl' not found" in power["rejected"][0]["reason"]
    status = lab.bench_status("dummy").data["benches"]["dummy"]
    assert (status["hub-port"]["status"], status["host-hub-port"]["status"]) == ("unavailable", "ok")
    assert status["no-host"]["detail"].endswith("missing' not found, or not executable")
    on_host = lab.power("host-hub-port", "off")
    assert on_host.ok and on_host.data["state"] == "off" and _off(hub) == {"1-1": [2], "2-1": [2]}
