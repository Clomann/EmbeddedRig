"""A/B over flashers: the same build, flash, boot and update flow through the dummy driver,
probe-rs and OpenOCD. The two tools are the simulator's fake executables, so the real
backends build and run their command lines."""

from __future__ import annotations

import json
import os
import shutil

import pytest
import yaml
from helpers import REPO_PROFILES

FLASHERS = {
    "dummy": {"driver": "dummy", "resource": "probe"},
    "probe-rs": {"driver": "probe-rs", "resource": "probe"},
    "openocd": {"driver": "openocd", "resource": "probe", "target_cfg": "target/dummy.cfg"},
}


@pytest.fixture
def fake_tools(sim, tmp_path, monkeypatch):
    bindir = sim.install_fake_tools(tmp_path / "bin")
    monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}{os.environ['PATH']}")
    return bindir


@pytest.fixture(params=sorted(FLASHERS))
def profiles(request, tmp_path, fake_tools):
    """The repo profiles with the dummy target's flash capability set to one flasher."""
    root = tmp_path / "profiles"
    shutil.copytree(REPO_PROFILES, root)
    path = root / "targets" / "dummy-device.yaml"
    data = yaml.safe_load(path.read_text())
    data["capabilities"]["flash"] = FLASHERS[request.param]
    path.write_text(yaml.safe_dump(data))
    return root


def tool_calls(bindir) -> list[list[str]]:
    log = bindir / "calls.jsonl"
    if not log.exists():
        return []
    return [[c["tool"], *c["args"]] for c in map(json.loads, log.read_text().splitlines())]


def test_flash_boot_and_update(mcp, profiles, fake_tools):
    flasher = yaml.safe_load((profiles / "targets" / "dummy-device.yaml").read_text())["capabilities"]["flash"]
    described = mcp("target_describe", target="dummy-device")["data"]["capabilities"]
    assert described["flash"]["selected"] == flasher["driver"]

    first = mcp("ensure_state", target="dummy-device", state="app")
    assert first["ok"], first
    forced = mcp("ensure_state", target="dummy-device", state="app", force=True)
    assert [s["skipped"] for s in forced["data"]["steps"] if s["step"] == "flash.ensure_image"] == [True]

    assert mcp("build", target="dummy-device", variant="v2")["ok"]
    assert mcp("flash", target="dummy-device")["ok"]
    assert mcp("reset", target="dummy-device")["ok"]
    assert mcp("console_expect", target="dummy-device", pattern=r"ready \(fw 2\.0\.0\)", timeout=3)["ok"]

    calls = tool_calls(fake_tools)
    if flasher["driver"] == "dummy":
        assert calls == []
    elif flasher["driver"] == "probe-rs":
        download = next(c for c in calls if c[1] == "download")
        assert download[:9] == ["probe-rs", "download", "--chip", "DUMMY0001", "--verify", "--binary-format",
                                "bin", "--base-address", "0x8000000"]
        assert {c[1] for c in calls} == {"download", "verify", "reset"}
    else:
        assert {tuple(c[:5]) for c in calls} == {("openocd", "-f", "interface/stlink.cfg", "-f", "target/dummy.cfg")}
        program = next(c[-1] for c in calls if c[-1].startswith("program "))
        assert program.startswith("program {") and program.endswith("} 0x8000000 verify exit")


@pytest.mark.parametrize("profiles", ["openocd", "probe-rs"], indirect=True)
def test_tool_errors_and_missing_tools(mcp, profiles, fake_tools, monkeypatch):
    driver = yaml.safe_load((profiles / "targets" / "dummy-device.yaml").read_text())["capabilities"]["flash"]["driver"]
    out = mcp("reset", target="dummy-device", kind="halt")
    if driver == "probe-rs":
        assert out["error"]["code"] == "not_supported"  # probe-rs has no reset-and-halt
    else:
        assert out["ok"], out

    corrupt = fake_tools.parent / "corrupt.hex"
    corrupt.write_text(":00000001FF\n")
    out = mcp("flash", target="dummy-device", image=str(corrupt))
    assert out["error"]["code"] == "tool_failed"
    assert out["error"]["details"]["exit_code"] == 1 and out["error"]["details"]["command"][0].endswith(driver)

    monkeypatch.setenv("PATH", os.defpath)
    caps = mcp("target_describe", target="dummy-device")["data"]["capabilities"]
    assert caps["flash"]["selected"] is None
    assert f"executable '{driver}' not found" in caps["flash"]["rejected"][0]["reason"]
