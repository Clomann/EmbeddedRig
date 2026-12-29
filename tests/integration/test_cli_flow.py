"""The CLI drives the dummy target command by command, each like a separate process."""

from __future__ import annotations

import json
import shutil

import pytest
from helpers import REPO_PROFILES

from embeddedrig.core.lab import Lab
from embeddedrig.frontends.cli.main import main


@pytest.fixture
def cli(env, state_dir, monkeypatch, capsys):
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("EMBEDDEDRIG_STATE_DIR", str(state_dir))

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
    code, out = cli("reset", "dummy-device", "--wait", "5")
    assert code == 0 and out.startswith("dummy-device: hard reset; rest answers after"), out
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


def test_test_command_fails_when_a_test_fails(cli, tmp_path):
    """For CI: the exit code says whether the bench suite passed."""
    from embeddedrig.simulators.dummy_device.image import build_image

    good, corrupt = tmp_path / "good.bin", tmp_path / "corrupt.bin"
    good.write_bytes(build_image("2.0.0"))
    data = bytearray(build_image("2.0.0"))
    data[len(data) // 2] ^= 0xFF
    corrupt.write_bytes(bytes(data))
    baseline = tmp_path / "baseline.bin"
    baseline.write_bytes(build_image("0.9.0"))

    code, out = cli("test", "dummy-device", "--image", str(good), "--baseline", str(baseline))
    assert code == 0 and "6 passed" in out, out
    code, out = cli("test", "dummy-device", "--image", str(corrupt), "--baseline", str(baseline))
    assert code == 1 and "1 failed" in out, out


def test_measure_and_decode(cli):
    code, out = cli("measure", "dummy-device", "PWM_OUT", "--quantity", "frequency", "--quantity", "duty_cycle",
                    "--duration", "0.02")
    assert code == 0 and out.startswith("dummy-device: PWM_OUT 1000 Hz, duty 10.0 %"), out
    # the idle mode's 10 % duty is no UART at 2000 baud: each frame misses its stop bit
    code, out = cli("decode", "dummy-device", "uart", "rx=PWM_OUT", "baud=2000", "--duration", "0.05")
    assert code == 0 and out.startswith("dummy-device: uart 10 frame(s), 10 with errors"), out
    code, out = cli("decode", "dummy-device", "uart", "rx=PWM_OUT", "baud=fast")
    assert code == 1 and "baud must be an integer" in out


def test_call_an_operation_of_the_device_api(cli, tmp_path, env, monkeypatch, capsys, state_dir):
    code, out = cli("call", "dummy-device", "set_mode", "mode=measure", "--via", "test_api")
    assert code == 0, out
    code, out = cli("--json", "call", "dummy-device", "get_status", "--wait", "3")
    assert code == 0 and json.loads(out)["data"]["result"]["mode"] == "measure", out  # over REST
    code, out = cli("call", "dummy-device", "set_mode", "mode=fast")
    assert code == 1 and out.startswith("error: "), out
    code, out = cli("call", "dummy-device", "no_such_op")
    assert code == 1 and "no_such_op" in out
    assert cli("call", "no-such-target", "get_status")[0] == 1

    # an argument declared as a string stays one, also if it looks like a number
    root = tmp_path / "profiles"
    shutil.copytree(REPO_PROFILES, root)
    api = root / "apis" / "dummy-device.yaml"
    api.write_text(api.read_text().replace("args: { mode: { enum: [idle, measure, sleep] } }", "args: { mode: { type: string } }"))
    main(["--profiles", str(root), "call", "dummy-device", "set_mode", "mode=123", "--via", "test_api"])
    assert "mode 123" in capsys.readouterr().out  # sent as text; the device then refuses it
