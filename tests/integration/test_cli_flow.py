"""The CLI drives the dummy target command by command, each like a separate process."""

from __future__ import annotations

import pytest
from helpers import REPO_PROFILES

from embedmcp.core.lab import Lab
from embedmcp.frontends.cli.main import main


@pytest.fixture
def cli(env, state_dir, monkeypatch, capsys):
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("EMBEDMCP_STATE_DIR", str(state_dir))

    def run(*args: str) -> tuple[int, str]:
        code = main(["--profiles", str(REPO_PROFILES), *args])
        return code, capsys.readouterr().out

    return run


def test_build_flash_reset_and_console(cli, env, state_dir):
    code, out = cli("ensure-state", "dummy-device", "app")
    assert code == 0, out
    code, out = cli("console", "dummy-device", "send", "version", "--expect", r"fw=1\.0\.0")
    assert code == 0 and "matched 'fw=1.0.0'" in out

    # A/B: the v2 build, flashed by a later command, boots with the new version
    assert cli("build", "dummy-device", "--variant", "v2")[0] == 0
    assert cli("flash", "dummy-device")[0] == 0
    code, out = cli("reset", "dummy-device", "--expect", r"ready \(fw 2\.0\.0\)")
    assert code == 0, out
    code, out = cli("console", "dummy-device", "read", "--duration", "0.2")
    assert code == 0 and out == ""  # the device is quiet after boot

    code, out = cli("console", "dummy-device", "expect", "never-printed", "--timeout", "0.2")
    assert code == 1 and out.startswith("error: ")

    # an MCP session (here: another Lab) holds the target: the CLI is refused
    holder = Lab(REPO_PROFILES, env=env, state_dir=state_dir, holder="agent-session")
    try:
        assert holder.acquire("dummy-device").ok
        code, out = cli("reset", "dummy-device")
        assert code == 1 and "agent-session" in out
    finally:
        holder.close()
    assert cli("reset", "dummy-device")[0] == 0

    # every command above, and the other session's acquire, is in the shared journal
    code, out = cli("journal", "--limit", "3")
    assert code == 0, out
    lines = out.splitlines()
    assert [line.split()[3] for line in lines] == ["acquire", "reset", "reset"]
    assert "agent-session" in lines[0] and "FAIL" in lines[1] and lines[2].split()[1] == "ok"
    code, out = cli("--json", "leases")
    assert code == 0 and '"dummy-device": null' in out
