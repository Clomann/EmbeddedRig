"""Device API scenarios: reads and commands on the dummy device's own interfaces, checked
against the operation schemas from the API profile."""

from __future__ import annotations

import shutil

import yaml
from helpers import REPO_PROFILES

from embedmcp.core.lab import Lab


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
    assert down["error"]["code"] == "resource_unavailable" and "not reachable" in down["summary"]
    assert mcp("device_interfaces", target="dummy-device")["data"]["interfaces"]["rest"]["reachable"] is False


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
