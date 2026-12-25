"""A/B over logic analyzers: the same captures through the dummy analyzer and through a Saleae,
here the headless Logic 2 automation server of logic2-automation with its simulated Logic 8,
so the real backend talks gRPC to the real server."""

from __future__ import annotations

import csv
import shutil
import socket
import subprocess
import time
from itertools import pairwise
from pathlib import Path

import pytest
import yaml
from helpers import REPO_PROFILES

from embeddedrig.core.lab import Lab

SIMULATED_LOGIC_8 = "F4243"


@pytest.fixture(scope="module")
def saleae_port():
    """A running headless automation server; its port."""
    automation = pytest.importorskip("saleae.automation", reason="logic2-automation is not installed")
    server = Path(automation.__file__).parent.parent / "automation_server" / "logic_automation_server"
    if not server.exists():
        pytest.skip("logic2-automation has no headless server for this platform")
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    proc = subprocess.Popen([server, "--port", str(port)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        deadline = time.monotonic() + 20
        while True:
            try:
                socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
                break
            except OSError:
                if time.monotonic() > deadline or proc.poll() is not None:
                    pytest.fail("headless automation server did not start")
                time.sleep(0.1)
        yield port
    finally:
        proc.terminate()
        proc.wait(10)


@pytest.fixture(params=["dummy", "saleae"])
def profiles(request, tmp_path):
    """The repo profiles with the dummy bench's analyzer set to one implementation."""
    root = tmp_path / "profiles"
    shutil.copytree(REPO_PROFILES, root)
    if request.param == "saleae":
        port = request.getfixturevalue("saleae_port")
        edit(root / "benches" / "dummy.yaml", lambda d: d["resources"].update(
            la={"type": "logic_analyzer", "backend": "saleae", "host": "127.0.0.1", "port": port,
                "device_id": SIMULATED_LOGIC_8, "export_dir": str(tmp_path / "exports")}))
        edit(root / "targets" / "dummy-device.yaml", lambda d: d["capabilities"]["logic"].update(driver="saleae"))
    return root


def test_an_analyzer_logic_2_doesnt_list(saleae_port, env, tmp_path):
    """Bench status checks the analyzer itself, not only the automation server: one that Logic 2
    doesn't list (unplugged, or its hub port switched off) is unavailable."""
    root = tmp_path / "profiles"
    shutil.copytree(REPO_PROFILES, root)
    edit(root / "benches" / "dummy.yaml", lambda d: d["resources"].update(
        la={"type": "logic_analyzer", "backend": "saleae", "host": "127.0.0.1", "port": saleae_port,
            "device_id": "0123456789ABCDEF"}))
    lab = Lab(root, env=env, state_dir=tmp_path / "state")
    try:
        la = lab.bench_status("dummy").data["benches"]["dummy"]["la"]
        assert la["status"] == "unavailable" and "0123456789ABCDEF is not connected to Logic 2" in la["detail"], la
    finally:
        lab.close()


def edit(path: Path, change) -> None:
    data = yaml.safe_load(path.read_text())
    change(data)
    path.write_text(yaml.safe_dump(data))


def rows_of(result) -> list[tuple[float, str]]:
    with open(result["data"]["file"]) as f:
        return [(float(t), level) for t, level in list(csv.reader(f))[1:]]


def test_capture_and_trigger(mcp, profiles):
    driver = yaml.safe_load((profiles / "targets" / "dummy-device.yaml").read_text())["capabilities"]["logic"]["driver"]
    assert mcp("target_describe", target="dummy-device")["data"]["capabilities"]["logic"]["selected"] == driver
    assert mcp("bench_status", bench="dummy")["data"]["benches"]["dummy"]["la"]["status"] == "ok"

    def capture(**args):
        result = mcp("signal_capture", target="dummy-device", signals=["PWM_OUT"], **args)
        assert result["ok"], result
        return result

    result = capture(duration_s=0.01)
    assert (result["data"]["start_s"], result["data"]["duration_s"]) == (0.0, 0.01)
    assert result["data"]["sample_rate_hz"] == 10_000_000
    pwm = result["data"]["signals"]["PWM_OUT"]
    assert pwm["channel"] == 0 and pwm["level_start"] in (0, 1) and pwm["rising_edges"] > 0
    assert rows_of(result)[0][0] == 0.0

    # the trigger edge is at 0; the time before it is kept (as much as was recorded before the
    # edge came), and nothing earlier
    for edge, levels in (("rising", ("0", "1")), ("falling", ("1", "0"))):
        result = capture(duration_s=0.005, trigger="PWM_OUT", edge=edge, pre_trigger_s=0.0005)
        rows, start = rows_of(result), result["data"]["start_s"]
        assert -0.0005 - 1e-9 <= start < 0 and rows[0][0] == start
        assert result["data"]["duration_s"] == pytest.approx(0.005 - start)
        before = [level for t, level in rows if t < 0][-1]
        at = next(level for t, level in rows if t == 0)
        assert (before, at) == levels, (edge, rows[:5])


def test_measure_and_decode_what_was_recorded(mcp, profiles):
    """Whatever each analyzer records (the simulated Logic 8 sends random levels), measuring and
    decoding its file agree with the edges in it."""
    result = mcp("signal_capture", target="dummy-device", signals=["PWM_OUT"], duration_s=0.02)
    file, rows = result["data"]["file"], rows_of(result)
    assert rows[-1][0] == pytest.approx(0.02)  # the file keeps where the capture ends
    edges = [(t, level) for (t, level), (_, before) in zip(rows[1:], rows) if level != before]
    assert edges, rows

    measured = mcp("signal_measure", target="dummy-device", signals=["PWM_OUT"], capture=file)
    pwm = measured["data"]["signals"]["PWM_OUT"]
    assert pwm["rising_edges"] == result["data"]["signals"]["PWM_OUT"]["rising_edges"]
    assert pwm["rising_edges"] + pwm["falling_edges"] == len(edges)
    widths = {"1": [], "0": []}
    for (a, level), (b, _) in pairwise(edges):
        widths[level].append(b - a)
    for level, name in (("1", "high"), ("0", "low")):
        stats = pwm["pulse_width_s"][name]
        assert (stats or {}).get("count", 0) == len(widths[level])
        if widths[level]:
            assert (stats["min"], stats["max"]) == pytest.approx((min(widths[level]), max(widths[level])), abs=1e-9)
    assert pwm["levels"]["high_s"] + pwm["levels"]["low_s"] == pytest.approx(0.02)

    # UART frames begin at falling edges
    decoded = mcp("signal_decode", target="dummy-device", capture=file,
                  decoders=[{"protocol": "uart", "rx": "PWM_OUT", "baud": 2000}])["data"]["decoded"]["uart"]
    falling = {round(t, 9) for t, level in edges if level == "0"}
    assert all(f["t"] in falling for f in decoded["frames"]), decoded

    # a fresh measurement records like signal_capture
    fresh = mcp("signal_measure", target="dummy-device", signals=["PWM_OUT"], duration_s=0.01, quantities=["edges"])
    assert fresh["ok"] and fresh["data"]["end_s"] == pytest.approx(0.01), fresh


@pytest.mark.parametrize("profiles", ["saleae"], indirect=True)
def test_saleae_reports_what_went_wrong(mcp, lab, profiles):
    result = mcp("signal_capture", target="dummy-device", signals=["PWM_OUT"], sample_rate_hz=123)
    assert result["error"]["code"] == "invalid_argument"
    assert "10000000" in result["summary"]  # the rates it offers

    # without device_id, a real analyzer must be connected: the server has only simulated ones
    mcp("target_release", target="dummy-device")
    bench = profiles / "benches" / "dummy.yaml"
    edit(bench, lambda d: d["resources"]["la"].pop("device_id"))
    lab.reload()
    result = mcp("signal_capture", target="dummy-device", signals=["PWM_OUT"])
    assert result["error"]["code"] == "resource_unavailable"
    assert "no analyzer connected" in result["summary"]

    # no server
    mcp("target_release", target="dummy-device")
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        free = s.getsockname()[1]
    edit(bench, lambda d: d["resources"]["la"].update(port=free))
    lab.reload()
    status = mcp("bench_status", bench="dummy")["data"]["benches"]["dummy"]["la"]
    assert status["status"] != "ok" and "no Logic 2 automation server" in str(status)
    result = mcp("signal_capture", target="dummy-device", signals=["PWM_OUT"])
    assert result["error"]["code"] == "no_driver_available"

    # no server, but the bench's Logic 2 UI has the analyzer: its viewer answers
    mcp("target_release", target="dummy-device")
    with socket.socket() as viewer:
        viewer.bind(("127.0.0.1", 0))
        viewer.listen()
        edit(bench, lambda d: d["resources"]["la"].update(ui_port=viewer.getsockname()[1]))
        lab.reload()
        status = mcp("bench_status", bench="dummy")["data"]["benches"]["dummy"]["la"]
        assert status["status"] != "ok" and "in use by the Logic 2 UI" in status["detail"]
        result = mcp("signal_capture", target="dummy-device", signals=["PWM_OUT"])
        assert not result["ok"] and "in use by the Logic 2 UI" in result["summary"]
