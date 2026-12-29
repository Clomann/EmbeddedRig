"""M1 exit criterion: an agent builds, flashes, resets and checks the boot log of the dummy
target, through the MCP tools against the running simulator."""

from __future__ import annotations

from pathlib import Path


def boot(mcp, variant=None) -> dict:
    """Build (optionally a variant), flash, reset; return the boot banner match."""
    built = mcp("build", target="dummy-device", **({"variant": variant} if variant else {}))
    assert built["ok"], built
    flashed = mcp("flash", target="dummy-device")
    assert flashed["ok"] and flashed["data"]["verified"], flashed
    assert mcp("reset", target="dummy-device")["ok"]
    ready = mcp("console_expect", target="dummy-device", pattern=r"ready \(fw (?P<fw>\S+)\)", timeout_s=3)
    assert ready["ok"], ready
    return ready


def test_build_flash_reset_boot_log_ab(mcp):
    # A: default build
    assert boot(mcp)["data"]["groups"]["fw"] == "1.0.0"
    mcp("console_send", target="dummy-device", data="version")
    assert mcp("console_expect", target="dummy-device", pattern=r"fw=1\.0\.0 hw=1")["ok"]

    # B: the v2 variant boots a different version on the same flow
    assert boot(mcp, "v2")["data"]["groups"]["fw"] == "2.0.0"
    log = mcp("console_read", target="dummy-device")["data"]
    assert "image ok: fw 2.0.0" in log["text"] and log["end"] > log["start"]
    assert mcp("console_read", target="dummy-device")["data"]["text"] == ""  # nothing new since

    built = mcp("build", target="dummy-device")
    names = {a["name"] for a in built["artifacts"]}
    assert names == {"image_bin", "build.log"}
    assert Path(built["data"]["artifacts"]["image_bin"]).is_file()


def test_failures_are_structured(mcp, tmp_path):
    broken = mcp("build", target="dummy-device", variant="broken")
    assert broken["error"]["code"] == "build_failed"
    assert "invalid version" in broken["error"]["details"]["log_tail"]
    assert Path(broken["error"]["details"]["log"]).is_file()

    assert mcp("flash", target="dummy-device")["error"]["code"] == "invalid_argument"  # nothing built
    assert mcp("flash", target="dummy-device", erase=True)["error"]["code"] == "safety_refused"

    corrupt = tmp_path / "corrupt.bin"
    corrupt.write_bytes(b"not firmware")
    assert mcp("flash", target="dummy-device", image=str(corrupt))["ok"]
    mcp("reset", target="dummy-device")
    out = mcp("console_expect", target="dummy-device", pattern="ready", timeout_s=1)
    assert out["error"]["code"] == "expect_mismatch"
    assert "no valid image: bad magic" in out["error"]["details"]["tail"]
