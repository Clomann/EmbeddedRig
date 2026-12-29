"""Two sessions (e.g. an agent and a test run) compete for the dummy target."""

from __future__ import annotations

import os
import subprocess
import sys

from helpers import REPO_PROFILES

from embeddedrig.core.lab import Lab


def test_second_session_is_refused_until_release(mcp, env, state_dir):
    other = Lab(REPO_PROFILES, env=env, state_dir=state_dir, holder="ci-run")
    try:
        first = mcp("target_acquire", target="dummy-device")
        assert first["ok"] and first["data"]["holder"] == "test-lab"
        assert "resource:dummy/probe" in first["data"]["keys"]
        assert mcp("target_acquire", target="dummy-device")["summary"].endswith("already held by test-lab")

        busy = other.acquire("dummy-device")
        assert not busy.ok and busy.error["code"] == "target_busy"
        assert "test-lab" in busy.summary
        lease = other.describe_target("dummy-device").data["lease"]
        assert lease["holder"] == "test-lab" and lease["held_here"] is False

        assert mcp("target_release", target="dummy-device")["data"]["released"] is True
        assert mcp("target_describe", target="dummy-device")["data"]["lease"] is None
        assert other.acquire("dummy-device").ok
        assert mcp("target_acquire", target="dummy-device")["error"]["code"] == "target_busy"
    finally:
        other.close()


# takes the target, says so, and keeps its console open until it is killed
_HOLDER = """
import sys, time
from embeddedrig.core.lab import Lab
lab = Lab(sys.argv[1], env=dict(__import__("os").environ), state_dir=sys.argv[2], holder="crashing-server")
print(lab.console_read("dummy-device").ok, flush=True)
time.sleep(60)
"""


def test_a_killed_holder_leaves_the_target_free(mcp, lab, env, state_dir):
    """A process that dies without any cleanup (a crash, kill -9) frees its lease at once, and
    the next session can use the target and its console."""
    holder = subprocess.Popen([sys.executable, "-c", _HOLDER, str(REPO_PROFILES), str(state_dir)],
                              env={**os.environ, **env}, stdout=subprocess.PIPE, text=True)
    try:
        assert holder.stdout.readline() == "True\n"
        busy = mcp("target_acquire", target="dummy-device")
        assert busy["error"]["code"] == "target_busy" and str(holder.pid) in busy["summary"]
    finally:
        holder.kill()
        holder.communicate()

    assert mcp("target_describe", target="dummy-device")["data"]["lease"] is None
    assert mcp("target_acquire", target="dummy-device")["ok"]
    assert mcp("reset", target="dummy-device")["ok"]
    assert mcp("console_expect", target="dummy-device", pattern="dummy-device ready", timeout_s=3)["ok"]
