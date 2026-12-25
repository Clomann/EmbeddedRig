"""ensure_state brings the dummy target into its 'app' state and only does what is needed."""

from __future__ import annotations


def steps(result: dict) -> dict[str, bool]:
    """step name -> skipped"""
    return {s["step"]: s["skipped"] for s in result["data"]["steps"]}


def test_app_state_runs_skips_and_recovers(mcp, tmp_path):
    first = mcp("ensure_state", target="dummy-device", state="app")
    assert first["ok"], first
    assert steps(first) == {
        "build": False,
        "flash.ensure_image": False,
        "reset.hard": False,
        "console.expect": False,
        "device.wait": False,
    }

    # nothing happened since: nothing runs
    again = mcp("ensure_state", target="dummy-device", state="app")
    assert again["data"]["skipped"] is True and again["data"]["steps"] == []

    # forced: the same image is not flashed again, but the target is reset
    forced = mcp("ensure_state", target="dummy-device", state="app", force=True)
    assert forced["ok"] and steps(forced)["flash.ensure_image"] is True
    assert steps(forced)["reset.hard"] is False

    # someone flashed a corrupt image: the state is left, ensure_state restores the build
    corrupt = tmp_path / "corrupt.bin"
    corrupt.write_bytes(b"garbage")
    mcp("flash", target="dummy-device", image=str(corrupt))
    recovered = mcp("ensure_state", target="dummy-device", state="app")
    assert recovered["ok"] and steps(recovered)["flash.ensure_image"] is False
    assert mcp("console_send", target="dummy-device", data="version")["ok"]
    assert mcp("console_expect", target="dummy-device", pattern=r"fw=1\.0\.0")["ok"]


def test_unknown_state_and_failing_step(mcp, sim):
    out = mcp("ensure_state", target="dummy-device", state="sleep")
    assert out["error"]["code"] == "invalid_argument" and out["error"]["details"]["available"] == ["app"]

    sim.device.boot_delay = 2.0  # boots too slowly for the 5 s expect at the end of 'app'
    failed = mcp("ensure_state", target="dummy-device", state="app")
    assert failed["ok"] is False and failed["error"]["code"] == "expect_mismatch"
    details = failed["error"]["details"]
    assert details["failed_step"] == "console.expect"
    assert [s["step"] for s in details["steps"]] == ["build", "flash.ensure_image", "reset.hard", "console.expect"]
