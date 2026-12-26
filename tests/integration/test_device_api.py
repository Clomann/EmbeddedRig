"""Device API scenarios: reads and commands on the dummy device's own interfaces, checked
against the operation schemas from the API profile."""

from __future__ import annotations

import shutil
import threading
import time

import yaml
from helpers import REPO_PROFILES, Proxy

from embeddedrig.core.lab import Lab
from embeddedrig.simulators.dummy_device.image import build_image


def result(out: dict) -> dict:
    assert out["ok"], out
    return out["data"]["result"]


def test_reads_and_commands_over_rest(mcp):
    assert result(mcp("device_call", target="dummy-device", op="get_version")) == {"fw": "0.9.0", "hw": 1}
    assert mcp("device_call", target="dummy-device", op="set_mode", args={"mode": "measure"})["data"]["via"] == "rest"
    status = result(mcp("device_call", target="dummy-device", op="get_status"))
    assert status["mode"] == "measure" and isinstance(status["uptime_s"], int)

    ifaces = mcp("device_interfaces", target="dummy-device")["data"]["interfaces"]
    assert ifaces["rest"]["reachable"] is True

    # raw access reaches what the profile does not declare, including device errors
    raw = mcp("http_request", target="dummy-device", iface="rest", method="PUT", path="/api/mode",
              body={"mode": "turbo"})
    assert raw["data"]["status"] == 400 and raw["data"]["body"] == {"error": "invalid mode 'turbo'"}
    assert mcp("http_request", target="dummy-device", iface="rest", method="GET", path="/api/nope")["data"][
        "status"] == 404


def test_rejected_arguments_device_errors_and_a_down_device(mcp):
    bad = mcp("device_call", target="dummy-device", op="set_mode", args={"mode": "turbo"})
    assert bad["error"]["code"] == "invalid_argument" and "'turbo' is not one of" in bad["summary"]
    missing = mcp("device_call", target="dummy-device", op="set_mode")
    assert missing["error"]["code"] == "invalid_argument" and "'mode' is a required property" in missing["summary"]
    unknown = mcp("device_call", target="dummy-device", op="self_destruct")
    assert unknown["error"]["details"]["available"] == ["get_status", "get_version", "measurement", "set_mode"]
    assert mcp("device_call", target="dummy-device", op="measurement")["error"]["code"] == "invalid_argument"

    mcp("reset", target="dummy-device", kind="halt")
    down = mcp("device_call", target="dummy-device", op="get_version")
    assert down["error"]["code"] == "resource_unavailable" and "no answer from the device" in down["summary"]
    assert mcp("device_interfaces", target="dummy-device")["data"]["interfaces"]["rest"]["reachable"] is False


def test_wait_until_the_device_answers(mcp, sim):
    """A device that boots answers again once it runs: device_wait repeats the call until then.
    One that stays down fails with timeout; a bad call fails at once."""
    mcp("reset", target="dummy-device", kind="halt")
    threading.Timer(0.6, sim.device.reset, args=("hard",)).start()  # someone resets it later
    back = mcp("device_wait", target="dummy-device", op="get_version", via="rest", timeout=5, interval=0.2)
    assert back["ok"], back
    assert back["data"]["result"] == {"fw": "0.9.0", "hw": 1} and back["data"]["attempts"] > 1

    mcp("reset", target="dummy-device", kind="halt")
    started = time.monotonic()
    down = mcp("device_wait", target="dummy-device", op="get_version", via="rest", timeout=0.6, interval=0.2)
    assert down["error"]["code"] == "timeout", down
    assert down["error"]["details"]["last_error"] == "resource_unavailable"
    assert time.monotonic() - started < 2
    bad = mcp("device_wait", target="dummy-device", op="set_mode", args={"mode": "turbo"}, timeout=5)
    assert bad["error"]["code"] == "invalid_argument"
    assert time.monotonic() - started < 3  # not retried


def test_busy_device_on_reads(sim, env, tmp_path):
    """A read that meets a busy device (409, e.g. another client on the same path) is retried
    like one that can't reach it; a command is not."""
    proxy = Proxy(sim.rest.port, busy=1)
    lab = Lab(REPO_PROFILES, env={**env, "DUMMY_DEVICE_HTTP_PORT": str(proxy.port)}, state_dir=tmp_path / "state")
    try:
        status = lab.device_call("dummy-device", "get_status", via="rest")
        assert status.ok, status.summary
        proxy.busy = 1
        command = lab.device_call("dummy-device", "set_mode", {"mode": "measure"}, via="rest")
        assert not command.ok and "409" in command.summary
    finally:
        lab.close()
        proxy.close()


def test_answer_that_breaks_the_result_schema(env, state_dir, tmp_path):
    root = tmp_path / "profiles"
    shutil.copytree(REPO_PROFILES, root)
    api = root / "apis" / "dummy-device.yaml"
    data = yaml.safe_load(api.read_text())
    data["operations"]["get_version"]["result"]["properties"]["fw"]["pattern"] = r"^1\."
    api.write_text(yaml.safe_dump(data))

    lab = Lab(root, env=env, state_dir=state_dir)
    try:
        out = lab.device_call("dummy-device", "get_version")
        assert out.error["code"] == "result_invalid"
        assert out.error["details"]["result"] == {"fw": "0.9.0", "hw": 1}
        assert "does not match '^1\\\\.'" in out.summary
    finally:
        lab.close()


def call(mcp, op: str, via: str, **args) -> dict:
    return result(mcp("device_call", target="dummy-device", op=op, via=via, **({"args": args} if args else {})))


def test_rest_and_serial_test_api_agree(mcp):
    """A/B over interfaces: the same operations give the same typed results."""
    assert call(mcp, "get_version", "rest") == call(mcp, "get_version", "test_api") == {"fw": "0.9.0", "hw": 1}

    for setter, reader in (("rest", "test_api"), ("test_api", "rest")):
        mode = "measure" if setter == "rest" else "sleep"
        assert call(mcp, "set_mode", setter, mode=mode) is None
        a, b = call(mcp, "get_status", reader), call(mcp, "get_status", setter)
        assert a.pop("uptime_s") <= b.pop("uptime_s")
        assert a == b == {"mode": mode, "temp_c": 21, "hum_pct": 40}

    ifaces = mcp("device_interfaces", target="dummy-device")["data"]["interfaces"]
    assert ifaces["rest"]["reachable"] is True and ifaces["test_api"]["open"] is True


def test_events_and_raw_serial_access(mcp):
    first = mcp("device_events", target="dummy-device", op="measurement")
    assert first["data"]["via"] == "test_api" and first["data"]["events"] == []

    call(mcp, "set_mode", "rest", mode="measure")
    time.sleep(0.7)
    # replies still parse while events arrive in between
    assert call(mcp, "get_status", "test_api")["mode"] == "measure"
    events = mcp("device_events", target="dummy-device", op="measurement")["data"]["events"]
    assert len(events) >= 2 and events[0]["data"] == {"temp": 21, "hum": 40}
    assert [e["cursor"] for e in events] == list(range(events[0]["cursor"], events[0]["cursor"] + len(events)))
    call(mcp, "set_mode", "rest", mode="idle")
    time.sleep(0.3)
    later = mcp("device_events", target="dummy-device")["data"]["events"]
    assert all(e["cursor"] > events[-1]["cursor"] for e in later)  # only new ones
    assert mcp("device_events", target="dummy-device")["data"]["events"] == []  # quiet in idle mode

    # raw access: try a command the profile does not declare
    mcp("iface_receive", target="dummy-device", iface="test_api", timeout=0)
    sent = mcp("iface_send", target="dummy-device", iface="test_api", data="6d6f6465207475726266f0d0a", hex=True)
    assert sent["error"]["code"] == "invalid_argument"  # odd-length hex
    mcp("iface_send", target="dummy-device", iface="test_api", data="mode turbo\r\n")
    got = mcp("iface_receive", target="dummy-device", iface="test_api", timeout=1)["data"]["text"]
    assert got.startswith("ERR 2 invalid mode 'turbo'\r\n")
    assert mcp("iface_send", target="dummy-device", iface="rest", data="x")["error"]["code"] == "not_supported"


def test_reset_and_flash_wait_until_the_device_answers(mcp, sim, tmp_path):
    """For a target without a console: with wait_s, reset and flash return once the interface's
    health request is answered, by the firmware that boots then, not the one that ran before."""
    sim.device.boot_delay = 0.2  # four lines of boot output
    back = mcp("reset", target="dummy-device", wait_s=10)
    assert back["ok"] and back["data"]["up"]["interface"] == "rest", back
    assert back["data"]["up"]["after_s"] >= 0.7 and "rest answers after" in back["summary"]
    assert sim.device.boots == 2 and result(mcp("device_call", target="dummy-device", op="get_status"))["uptime_s"] == 0

    image = tmp_path / "v2.bin"
    image.write_bytes(build_image("2.0.0"))
    flashed = mcp("flash", target="dummy-device", image=str(image), wait_s=10)
    assert flashed["ok"] and flashed["data"]["up"]["after_s"] >= 0.7, flashed
    assert result(mcp("device_call", target="dummy-device", op="get_version"))["fw"] == "2.0.0"

    # a firmware that never comes up: what was done stays in the message
    image.write_bytes(b"\x00" * 64)
    lost = mcp("flash", target="dummy-device", image=str(image), wait_s=1.0)
    assert lost["error"]["code"] == "timeout" and "but rest did not answer within 1 s" in lost["summary"], lost
    assert lost["summary"].startswith("dummy-device: flashed v2.bin")
    assert mcp("reset", target="dummy-device", kind="halt", wait_s=1)["error"]["code"] == "invalid_argument"
