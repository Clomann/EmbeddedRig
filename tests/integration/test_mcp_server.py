"""Discovery through the MCP server, against the dummy profiles and a running simulator."""

from __future__ import annotations

import asyncio
import inspect
import time

import pytest

from embeddedrig.core.journal_export import to_pytest
from embeddedrig.core.lab import Lab
from embeddedrig.frontends.pytest_plugin.fixtures import BenchTarget


def test_discovery_tools_are_read_only(mcp):
    tools = {t.name: t for t in asyncio.run(mcp.server.list_tools())}
    assert {"target_list", "target_describe", "bench_status"} <= set(tools)
    assert tools["target_list"].annotations.read_only_hint is True


def test_describe_dummy_target(mcp, pytestconfig):
    listing = mcp("target_list")
    assert listing["ok"] and [t["name"] for t in listing["data"]["targets"]] == ["dummy-device", "dummy-firmware-renode", "zephyr-shell-renode"]

    out = mcp("target_describe", target="dummy-device")
    assert out["ok"], out["summary"]
    d = out["data"]
    caps = d["capabilities"]
    assert caps["flash"]["selected"] == "dummy"
    assert caps["reset"]["via"] == "flash" and caps["reset"]["selected"] == "dummy"
    assert caps["build"]["selected"] == "command"
    assert caps["console"]["selected"] == (pytestconfig.getoption("--console-driver") or "serial-console")
    assert caps["update"]["selected"] == "step-updater"
    assert d["interfaces"]["rest"]["usable"] and d["interfaces"]["test_api"]["usable"]
    assert {o["name"] for o in d["operations"]} == {"get_version", "get_status", "set_mode", "measurement"}
    assert d["default_interface"] == "rest"


def test_unknown_target_is_a_structured_error(mcp):
    out = mcp("target_describe", target="dummy-devise")
    assert out["ok"] is False and out["error"]["code"] == "unknown_target"
    assert "did you mean dummy-device" in out["summary"]


def test_bench_status_sees_the_simulator(mcp, sim):
    res = mcp("bench_status", bench="dummy")["data"]["benches"]["dummy"]
    assert res["probe"]["status"] == "ok"
    assert res["uart-con"]["status"] == "ok"
    assert res["uart-api"]["status"] == "ok"
    assert res["dut-net"]["status"] == "ok"

    sim.stop()
    res = mcp("bench_status", bench="dummy")["data"]["benches"]["dummy"]
    assert res["probe"]["status"] == "unavailable" and "not reachable" in res["probe"]["detail"]
    # a target's name: the resources it uses, on its bench
    status = mcp("bench_status", bench="dummy-device")
    assert status["summary"].startswith("dummy-device on dummy: "), status
    used = status["data"]["benches"]
    assert list(used) == ["dummy"] and set(res) - set(used["dummy"]) == {"scope"}
    assert res["dut-net"]["status"] == "unavailable"
    flash = mcp("target_describe", target="dummy-device")["data"]["capabilities"]["flash"]
    assert flash["selected"] is None and "not reachable" in flash["rejected"][0]["reason"]


def test_a_misspelt_argument_is_not_ignored(mcp, sim):
    wrong = mcp("flash", target="dummy-device", slott="cm4")
    assert wrong["error"]["code"] == "invalid_argument", wrong
    assert wrong["summary"] == "flash has no argument 'slott', did you mean 'slot'?"
    assert mcp("target_list", board="x")["summary"] == "target_list has no argument 'board' (it has: none)"


def test_an_old_tool_name_still_works_and_says_the_new_one(mcp):
    assert "device_interfaces" not in {t.name for t in asyncio.run(mcp.server.list_tools())}
    new = mcp("iface_list", target="dummy-device")
    old = mcp("device_interfaces", target="dummy-device")
    assert old["ok"] and list(old["data"]["interfaces"]) == list(new["data"]["interfaces"])
    assert old["warnings"] == ["'device_interfaces' is called 'iface_list' now; the old name works until 1.0", *new["warnings"]]


def test_old_argument_names_still_work_and_are_not_ignored(mcp, lab):
    note = "'timeout' is called 'timeout_s' now; the old name works until 1.0"
    started = time.monotonic()
    old = mcp("console_expect", target="dummy-device", pattern="never", timeout=0.2)
    assert old["error"]["code"] == "expect_mismatch" and old["warnings"][0] == note
    assert time.monotonic() - started < 4  # the default is 5 s
    with pytest.warns(DeprecationWarning, match="'interval' is called 'interval_s' now"):
        BenchTarget(lab, "dummy-device").wait_for("get_version", timeout=5, interval=0.1)
    # recorded before the rename: the export has the new names
    entry = {"op": "power", "ok": True, "args": {"action": "cycle", "off_time": 0.3}}
    code, steps, _ = to_pytest([entry], "dummy-device", lambda op: inspect.signature(getattr(Lab, op)))
    assert steps == 1 and 'target.power("cycle", off_time_s=0.3)' in code
