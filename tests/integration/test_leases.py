"""Two sessions (e.g. an agent and a test run) compete for the dummy target."""

from __future__ import annotations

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
