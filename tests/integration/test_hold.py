"""`embeddedrig hold`: another tool (e.g. a debugger's MCP server over stdio) runs while the CLI
holds the target's lease; everyone else gets target_busy until it exits."""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

from helpers import REPO_PROFILES

from embeddedrig.core.lab import Lab

# reads one line and answers it, like a stdio server, then exits with its own code
_TOOL = "import sys; sys.stdout.write(sys.stdin.readline().upper()); sys.stdout.flush(); sys.exit(3)"


def _embeddedrig(env, state_dir, *args: str) -> subprocess.Popen:
    exe = Path(sys.executable).parent / "embeddedrig"
    return subprocess.Popen(
        [str(exe), "--profiles", str(REPO_PROFILES), *args],
        env={**os.environ, **env, "EMBEDDEDRIG_STATE_DIR": str(state_dir)},
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )


def _holder(lab: Lab) -> dict | None:
    return lab.lease_status().data["targets"]["dummy-device"]


def test_hold_keeps_the_lease_while_the_tool_talks_over_stdio(env, state_dir):
    other = Lab(REPO_PROFILES, env=env, state_dir=state_dir, holder="agent-session")
    try:
        hold = _embeddedrig(env, state_dir, "hold", "dummy-device", "--", sys.executable, "-c", _TOOL)
        deadline = time.monotonic() + 60
        while _holder(other) is None and hold.poll() is None and time.monotonic() < deadline:
            time.sleep(0.05)
        assert _holder(other)["pid"] == hold.pid, hold.stderr.read() if hold.poll() is not None else ""

        refused = other.reset("dummy-device")
        assert refused.error["code"] == "target_busy" and str(hold.pid) in refused.summary

        out, err = hold.communicate("ping\n", timeout=60)
        assert (hold.returncode, out, err) == (3, "PING\n", "")  # stdout is the tool's alone
        assert _holder(other) is None
        assert other.reset("dummy-device").ok

        # a tool that cannot start: an error on stderr, and the lease is free again
        other.release("dummy-device")
        failed = _embeddedrig(env, state_dir, "hold", "dummy-device", "--", "no-such-tool-xyz")
        out, err = failed.communicate(timeout=60)
        assert failed.returncode == 1 and out == "" and "cannot run no-such-tool-xyz" in err
        assert _holder(other) is None
    finally:
        other.close()
