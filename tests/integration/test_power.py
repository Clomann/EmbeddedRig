"""Power switching on the dummy bench. The dummy target's outlet is a ``command`` power
switch, like a relay board's command line tool: its commands act outside the simulator,
writing the outlet's state to a file and logging each switch."""

from __future__ import annotations

import shlex
import shutil

import pytest
import yaml
from helpers import REPO_PROFILES

from embedmcp.core.lab import Lab

TARGET = "dummy-device"


@pytest.fixture
def outlets(tmp_path):
    """Each outlet's state file; the log of every switch, in order."""
    return {"dut": tmp_path / "dut-power", "aux": tmp_path / "aux-power", "log": tmp_path / "switched.log"}


def _switch(name: str, word: str, outlets) -> str:
    state, log = shlex.quote(str(outlets[name])), shlex.quote(str(outlets["log"]))
    return f"echo {word} > {state}; echo {name}-{word} >> {log}"


@pytest.fixture
def profiles(tmp_path, outlets):
    """The repo profiles plus two outlets on the dummy bench: the dummy target's, which can
    tell its state, and one for a second target, which can't."""
    root = tmp_path / "profiles"
    shutil.copytree(REPO_PROFILES, root)
    bench_path = root / "benches" / "dummy.yaml"
    bench = yaml.safe_load(bench_path.read_text())
    bench["resources"]["dut-power"] = {
        "type": "power_switch", "backend": "command",
        "on": _switch("dut", "on", outlets), "off": _switch("dut", "off", outlets),
        "state": f"cat {shlex.quote(str(outlets['dut']))}",
    }
    bench["resources"]["aux-power"] = {
        "type": "power_switch", "backend": "command",
        "on": _switch("aux", "on", outlets), "off": _switch("aux", "off", outlets),
    }
    bench_path.write_text(yaml.safe_dump(bench))
    target_path = root / "targets" / f"{TARGET}.yaml"
    target = yaml.safe_load(target_path.read_text())
    target["capabilities"]["power"] = {"resource": "dut-power"}
    target_path.write_text(yaml.safe_dump(target))
    for name, caps in (("aux-device", {"power": {"resource": "aux-power"}}), ("no-power", {})):
        doc = {"target": name, "board": "dummy-board", "bench": "dummy", "capabilities": caps}
        (root / "targets" / f"{name}.yaml").write_text(yaml.safe_dump(doc))
    return root


def _log(outlets) -> list[str]:
    return outlets["log"].read_text().split() if outlets["log"].exists() else []


def test_power_off_on_and_cycle(lab, profiles, env, state_dir, outlets):
    start = lab.journal_read(limit=1).data["end"]
    power = lab.describe_target(TARGET).data["capabilities"]["power"]
    assert (power["selected"], power["source"], power["resource"]) == ("command", "resource", "dut-power")

    off = lab.power(TARGET, "off")
    assert off.ok, off.summary
    assert off.summary == f"{TARGET}: power off (outlet off)" and off.data["state"] == "off"
    assert outlets["dut"].read_text().strip() == "off"
    on = lab.power(TARGET, "on")
    assert on.ok and on.data["state"] == "on" and outlets["dut"].read_text().strip() == "on"

    cycled = lab.power(TARGET, "cycle", off_time=0.3)
    assert cycled.ok and cycled.data["state"] == "on"
    assert cycled.data["off_time_s"] == 0.3 and cycled.data["duration_s"] >= 0.3
    assert _log(outlets) == ["dut-off", "dut-on", "dut-off", "dut-on"]

    # an outlet that can't tell its state still switches; the result says it doesn't know
    aux = lab.power("aux-device", "off")
    assert aux.ok and aux.data["state"] is None and aux.summary.endswith("(outlet unknown)")

    # the outlet is a bench resource: whoever holds the target holds it, a target on another
    # outlet stays free
    assert "resource:dummy/dut-power" in lab.acquire(TARGET).data["keys"]
    assert lab.release("aux-device").ok
    other = Lab(profiles, env=env, state_dir=state_dir, holder="other-session")
    try:
        busy = other.power(TARGET, "off")
        assert busy.error["code"] == "target_busy" and outlets["dut"].read_text().strip() == "on"
        assert other.power("aux-device", "on").ok
    finally:
        other.close()

    refused = lab.power("no-power", "on")
    assert refused.error["code"] == "not_supported" and "no 'power' capability" in refused.summary
    assert lab.power(TARGET, "toggle").error["code"] == "invalid_argument"
    assert _log(outlets) == ["dut-off", "dut-on", "dut-off", "dut-on", "aux-off", "aux-on"]

    entries = [e for e in lab.journal_read(start).data["entries"] if e["op"] == "power"]
    assert [(e["target"], e["args"]["action"], e["ok"], e["error"]) for e in entries] == [
        (TARGET, "off", True, None), (TARGET, "on", True, None), (TARGET, "cycle", True, None),
        ("aux-device", "off", True, None), (TARGET, "off", False, "target_busy"),
        ("aux-device", "on", True, None), ("no-power", "on", False, "not_supported"),
        (TARGET, "toggle", False, "invalid_argument"),
    ]
    assert entries[2]["args"]["off_time"] == 0.3
