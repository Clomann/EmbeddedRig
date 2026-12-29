"""Power switching on the dummy bench. The dummy target's outlet is a ``command`` power
switch, like a relay board's command line tool: its commands act outside the simulator,
writing the outlet's state to a file and logging each switch. The console's port is a device
node that they remove and, a moment after power on, restore, as a USB-UART on the switched
cable disappears and enumerates again."""

from __future__ import annotations

import json
import shlex
import shutil
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
import yaml
from helpers import REPO_PROFILES

from embeddedrig.core.lab import Lab
from embeddedrig.frontends.cli.main import main
from embeddedrig.frontends.pytest_plugin import OperationFailed
from embeddedrig.frontends.pytest_plugin.fixtures import BenchTarget

TARGET = "dummy-device"


@pytest.fixture
def outlets(tmp_path, sim):
    """Each outlet's state file; the log of every switch, in order; the console's device node
    and the simulator's pty behind it."""
    return {"dut": tmp_path / "dut-power", "aux": tmp_path / "aux-power", "log": tmp_path / "switched.log",
            "node": tmp_path / "ttyACM-dummy", "pty": sim.console.port.path}


@pytest.fixture
def env(sim, tmp_path, outlets):
    outlets["node"].symlink_to(outlets["pty"])
    return {**sim.env(), "DUMMY_DEVICE_WORKDIR": str(tmp_path / "work"), "DUMMY_DEVICE_CONSOLE_PTY": str(outlets["node"])}


def _switch(name: str, word: str, outlets) -> str:
    state, log = shlex.quote(str(outlets[name])), shlex.quote(str(outlets["log"]))
    cmd = f"echo {word} > {state}; echo {name}-{word} >> {log}"
    if name != "dut":
        return cmd
    node, pty = shlex.quote(str(outlets["node"])), shlex.quote(str(outlets["pty"]))
    if word == "off":
        return f"{cmd}; rm -f {node}"
    return f"{cmd}; (sleep 0.3; ln -sf {pty} {node}) >/dev/null 2>&1 &"


@pytest.fixture
def profiles(tmp_path, outlets):
    """The repo profiles plus two outlets on the dummy bench: the dummy target's, which can
    tell its state and powers the console's port, and one for other targets, which can't."""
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
    target["capabilities"]["power"] = {"resource": "dut-power", "powers": ["uart-con"]}
    target_path.write_text(yaml.safe_dump(target))
    bench["resources"]["ghost"] = {"type": "serial_port", "path": str(tmp_path / "never-there")}
    # their variables are empty and unset
    bench["resources"]["folder"] = {"type": "serial_port", "path": f"{tmp_path}/by-id/${{NO_PORT:-}}"}
    bench["resources"]["unset"] = {"type": "network_endpoint", "host": "${NO_HOST}", "port": 80}
    bench_path.write_text(yaml.safe_dump(bench))
    others = {
        "aux-device": {"power": {"resource": "aux-power"}},
        "no-power": {},
        "lost-device": {"power": {"resource": "aux-power", "powers": ["ghost"], "powers_timeout": 0.5}},
        "mistaken": {"power": {"resource": "aux-power", "powers": ["folder", "unset"]}},
        "bad-powers": {"power": {"resource": "aux-power", "powers": ["nowhere", "aux-power"]},
                       "flash": {"driver": "dummy", "resource": "probe", "powers": ["uart-con"]}},
    }
    for name, caps in others.items():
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

    cycled = lab.power(TARGET, "cycle", off_time_s=0.3)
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

    # wait for the device itself, where an interface can tell; else refused before switching
    waited = lab.power(TARGET, "on", wait_s=5)
    assert waited.ok and waited.data["up"]["interface"] == "rest", waited.summary
    assert "; rest answers after" in waited.summary
    assert lab.power(TARGET, "off", wait_s=5).error["code"] == "invalid_argument"
    deaf = lab.power("aux-device", "off", wait_s=5)
    assert deaf.error["code"] == "invalid_argument"
    deaf = lab.power("aux-device", "cycle", wait_s=5)
    assert deaf.error["code"] == "not_supported" and "no interface has a health request" in deaf.summary

    refused = lab.power("no-power", "on")
    assert refused.error["code"] == "not_supported" and "no 'power' capability" in refused.summary
    assert lab.power(TARGET, "toggle").error["code"] == "invalid_argument"
    assert _log(outlets) == ["dut-off", "dut-on", "dut-off", "dut-on", "aux-off", "aux-on", "dut-on"]

    entries = [e for e in lab.journal_read(start).data["entries"] if e["op"] == "power"]
    assert [(e["target"], e["args"]["action"], e["ok"], e["error"]) for e in entries] == [
        (TARGET, "off", True, None), (TARGET, "on", True, None), (TARGET, "cycle", True, None),
        ("aux-device", "off", True, None), (TARGET, "off", False, "target_busy"),
        ("aux-device", "on", True, None), (TARGET, "on", True, None), (TARGET, "off", False, "invalid_argument"),
        ("aux-device", "off", False, "invalid_argument"), ("aux-device", "cycle", False, "not_supported"),
        ("no-power", "on", False, "not_supported"),
        (TARGET, "toggle", False, "invalid_argument"),
    ]
    assert entries[2]["args"]["off_time_s"] == 0.3


def test_what_loses_power_with_the_target_comes_back(lab, outlets):
    assert lab.console_send(TARGET, "version").ok
    assert lab.console_expect(TARGET, r"fw=\S+").ok
    assert lab.console_peek(TARGET).data["open"] is True

    # the console is closed before the power goes, and its port goes with it
    off = lab.power(TARGET, "off")
    assert off.ok and off.data["powers"] == ["uart-con"] and off.data["back"] == {}
    assert lab.console_peek(TARGET).data["open"] is False
    assert not outlets["node"].exists()
    gone = lab.console_send(TARGET, "version")
    assert gone.error["code"] == "no_driver_available" and "ttyACM-dummy does not exist" in gone.summary

    # after power on, the operation returns once the port is back, and says when it was
    on = lab.power(TARGET, "on")
    assert on.ok, on.summary
    back = on.data["back"]["uart-con"]
    assert back["status"] == "ok" and back["after_s"] >= 0.3 and "back: uart-con after" in on.summary
    assert lab.console_send(TARGET, "version").ok
    assert lab.console_expect(TARGET, r"fw=\S+").ok

    cycled = lab.power(TARGET, "cycle", off_time_s=0.1)
    assert cycled.ok and cycled.data["back"]["uart-con"]["after_s"] >= 0.3
    assert lab.console_send(TARGET, "version").ok and lab.console_expect(TARGET, r"fw=\S+").ok

    # what doesn't come back fails the operation, by name; it is part of the target's lease
    lost = lab.power("lost-device", "on")
    assert lost.error["code"] == "resource_unavailable"
    assert "ghost did not come back within 0.5 s" in lost.summary
    assert lost.error["details"]["resources"]["ghost"]["status"] == "unavailable"
    assert "resource:dummy/ghost" in lab.acquire("lost-device").data["keys"]

    warnings = lab.describe_target("bad-powers").warnings
    assert "config: capabilities.power.powers: resource 'nowhere' not found on bench 'dummy'" in warnings
    assert "config: capabilities.power.powers: 'aux-power' is the outlet itself" in warnings
    assert "config: capabilities.flash: 'powers' belongs to the power capability" in warnings


def test_no_power_on_that_can_never_be_confirmed(lab, outlets):
    """A resource that can't come back as it is configured is refused before switching; one that is
    just away (as ghost above, or everything while the power is off) isn't."""
    for action in ("cycle", "on"):
        refused = lab.power("mistaken", action)
        assert refused.error["code"] == "config_error" and "not switched" in refused.summary, refused
        assert "by-id/ is a directory, not a serial port" in refused.summary
        assert "unset: unset environment variable in ${NO_HOST}" in refused.summary
    assert _log(outlets) == []
    off = lab.power("mistaken", "off")
    assert off.ok and off.warnings[0].startswith("power on will be refused: folder: "), off
    assert _log(outlets) == ["aux-off"]


def test_power_through_mcp_the_cli_and_the_fixture(mcp, lab, profiles, env, state_dir, outlets, monkeypatch, capsys):
    start = lab.journal_read(limit=1).data["end"]
    cycled = mcp("power", target=TARGET, action="cycle", off_time_s=0.1)
    assert cycled["ok"] and cycled["data"]["state"] == "on" and cycled["data"]["back"]["uart-con"]["status"] == "ok"

    target = BenchTarget(lab, TARGET)
    assert target.power("off")["state"] == "off"
    with pytest.raises(OperationFailed) as refused:
        BenchTarget(lab, "no-power").power("on")
    assert refused.value.code == "not_supported"

    # the CLI is a session of its own: it takes the lease once this one lets go
    assert lab.release(TARGET).ok
    for key, value in {**env, "EMBEDDEDRIG_STATE_DIR": str(state_dir)}.items():
        monkeypatch.setenv(key, value)
    assert main(["--profiles", str(profiles), "power", TARGET, "on"]) == 0
    assert capsys.readouterr().out.startswith(f"{TARGET}: power on (outlet on); back: uart-con after")
    assert outlets["dut"].read_text().strip() == "on"

    code = mcp("journal_export", target=TARGET, since=start)["data"]["code"]
    steps = [line.strip() for line in code.splitlines() if line.strip().startswith("target.power")]
    assert steps == ['target.power("cycle", off_time_s=0.1)', 'target.power("off")', 'target.power("on")']


class SmartPlug(BaseHTTPRequestHandler):
    """A Shelly plug's RPC (Gen 2): Switch.Set and Switch.GetStatus. ``hang`` makes it accept
    requests and never answer, like a plug that lost its Wi-Fi."""

    on, hang, broken = False, False, False

    def do_POST(self) -> None:
        plug = type(self)
        if plug.hang:
            time.sleep(10)
            return
        if plug.broken:
            self.send_error(500)
            return
        call = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        assert self.path == "/rpc" and call["params"]["id"] == "0", call  # labgrid sends the index as text
        if call["method"] == "Switch.Set":
            plug.on = call["params"]["on"]
        body = json.dumps({"id": call["id"], "result": {"output": plug.on}}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args) -> None:
        pass


def test_smart_plug_through_labgrid(tmp_path, sim, state_dir):
    """An outlet on the network, switched by labgrid's driver for it (decision 0008)."""
    plug = type("Plug", (SmartPlug,), {})
    server = ThreadingHTTPServer(("127.0.0.1", 0), plug)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    root = tmp_path / "plug-profiles"
    shutil.copytree(REPO_PROFILES, root)
    outlet = {"type": "power_switch", "backend": "labgrid", "model": "shelly_gen2",
              "host": f"http://admin:secret@127.0.0.1:{server.server_port}"}
    (root / "benches" / "plugs.yaml").write_text(yaml.safe_dump(
        {"bench": "plugs", "resources": {"plug": outlet, "typo": {**outlet, "model": "shelly"}}}))
    for name, limit in (("plugged", {}), ("impatient", {"timeout": 1})):
        (root / "targets" / f"{name}.yaml").write_text(yaml.safe_dump(
            {"target": name, "board": "dummy-board", "bench": "plugs",
             "capabilities": {"power": {"resource": "plug", **limit}}}))
    lab = Lab(root, env=sim.env(), state_dir=state_dir, holder="test-lab")
    try:
        status = lab.bench_status("plugs").data["benches"]["plugs"]
        assert status["plug"]["status"] == "ok", status
        assert status["typo"]["status"] == "unavailable" and "shelly_gen2" in status["typo"]["detail"]

        on = lab.power("plugged", "on")
        assert on.ok and on.data["state"] == "on" and plug.on, on.summary
        off = lab.power("plugged", "off")
        assert off.ok and off.data["state"] == "off" and not plug.on, off.summary

        plug.broken = True  # requests names the whole URL here
        broken = lab.power("plugged", "on")
        assert broken.error["code"] == "tool_failed" and "500 Server Error" in broken.summary, broken
        assert "secret" not in json.dumps(broken.to_dict()), broken

        plug.hang = True
        assert lab.release("plugged").ok
        hung = lab.power("impatient", "on")
        assert hung.error["code"] == "timeout" and "after 1 s" in hung.summary, hung
        assert "secret" not in json.dumps(hung.to_dict()), hung

        server.shutdown()
        server.server_close()
        assert lab.release("impatient").ok
        gone = lab.power("plugged", "on")
        assert gone.error["code"] == "tool_failed" and "refused" in gone.summary, gone
        assert "secret" not in gone.summary
    finally:
        lab.close()
