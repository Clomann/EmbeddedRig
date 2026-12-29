"""journal_export end to end: an exploratory session through the MCP tools becomes a pytest file,
which then runs in its own process through the pytest plugin against the same simulator. It
passes while the device behaves as recorded and fails once it doesn't (A/B: running vs halted)."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from helpers import REPO_PROFILES

from embeddedrig.simulators.dummy_device.image import build_image

TARGET = "dummy-device"


def _replay(path: Path, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "pytest", str(path), "-p", "no:cacheprovider", "-q",
         "--embeddedrig-target", TARGET, "--embeddedrig-profiles", str(REPO_PROFILES)],
        env={**os.environ, **env}, capture_output=True, text=True, timeout=120, check=False,
    )


def test_session_becomes_a_replayable_test(mcp, lab, sim, env, state_dir, tmp_path):
    start = lab.journal_read(limit=1).data["end"]
    corrupt = bytearray(build_image("2.0.0"))
    corrupt[-1] ^= 0xFF
    (tmp_path / "corrupt.bin").write_bytes(bytes(corrupt))

    # an exploratory session, including a mistake and two expected failures
    assert mcp("device_call", target=TARGET, op="get_version", via="rest")["ok"]
    assert mcp("device_call", target=TARGET, op="set_mode", args={"mode": "measure"}, via="test_api")["ok"]
    assert mcp("device_call", target=TARGET, op="get_status")["ok"]
    assert mcp("device_wait", target=TARGET, op="get_status", via="rest", timeout_s=5)["ok"]
    assert not mcp("device_call", target=TARGET, op="fly")["ok"]  # a bad call, left out
    assert mcp("device_call", target=TARGET, op="set_mode", args={"mode": "idle"})["ok"]
    assert mcp("console_send", target=TARGET, data="version")["ok"]
    assert mcp("console_expect", target=TARGET, pattern=r"fw=0\.9\.0 hw=1")["ok"]
    failed_update = mcp("device_update", target=TARGET, image=str(tmp_path / "corrupt.bin"))
    assert failed_update["error"]["code"] == "update_failed"
    assert not mcp("console_expect", target=TARGET, pattern="never", timeout_s=0.3)["ok"]

    exported = mcp("journal_export", target=TARGET, since=start)
    assert exported["ok"], exported["summary"]
    data = exported["data"]
    assert data["steps"] == 9
    assert [(s["op"], s["reason"].split(" (")[0]) for s in data["skipped"]] == [
        ("device_call", "failed on the bench or the call")
    ]
    code = data["code"]
    assert 'target.call("set_mode", via="test_api", mode="measure")' in code
    assert 'target.wait_for("get_status", via="rest", timeout_s=5.0)' in code
    assert 'target.run("console_expect", pattern=r"fw=0\\.9\\.0 hw=1")' in code
    assert code.count("pytest.raises(OperationFailed)") == 2

    # the CLI writes the same file
    cli = subprocess.run(
        [str(Path(sys.executable).parent / "embeddedrig"), "--profiles", str(REPO_PROFILES),
         "journal-export", TARGET, "--since", str(start)],
        env={**os.environ, **env, "EMBEDDEDRIG_STATE_DIR": str(state_dir)},
        capture_output=True, text=True, timeout=60, check=False,
    )
    assert cli.returncode == 0, cli.stderr
    assert cli.stdout == code
    assert "left out: device_call" in cli.stderr

    # A: the replay passes against the device that was recorded
    test_file = tmp_path / "test_replay.py"
    test_file.write_text(code)
    assert mcp("target_release", target=TARGET)["ok"]
    replay_env = {**env, "EMBEDDEDRIG_STATE_DIR": str(state_dir)}
    run = _replay(test_file, replay_env)
    assert run.returncode == 0, run.stdout[-3000:]
    assert "1 passed" in run.stdout

    # B: with the device down, the same replay fails
    sim.device.halt()
    run = _replay(test_file, replay_env)
    assert run.returncode == 1, run.stdout[-3000:]
    assert "1 failed" in run.stdout
