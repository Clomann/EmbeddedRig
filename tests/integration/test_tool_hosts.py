"""Tools on another host: the build and the flash run over SSH, against a real SSH server on this
machine that deploy/tools/tool-host starts, as in a tool container."""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import time
from getpass import getuser
from pathlib import Path

import pytest
import yaml
from helpers import REPO_PROFILES

from embeddedrig.bench.tool_host import ToolHost
from embeddedrig.core.lab import Lab

SSHD = shutil.which("sshd") or shutil.which("/usr/sbin/sshd")
pytestmark = pytest.mark.skipif(not (SSHD and shutil.which("ssh")), reason="needs an OpenSSH server")
ENTRYPOINT = Path(__file__).parents[2] / "deploy" / "tools" / "tool-host"


@pytest.fixture
def tools(sim, tmp_path):
    """A running tool host with the simulator's fake probe tools: its bench resource."""
    login = tmp_path / "login"
    login.mkdir()
    with socket.create_server(("127.0.0.1", 0)) as s:
        port = s.getsockname()[1]
    bindir = sim.install_fake_tools(tmp_path / "tool-bin")
    path = os.pathsep.join([str(bindir), str(Path(sys.executable).parent), os.environ["PATH"]])
    env = {**os.environ, "PATH": path, "TOOL_LOGIN": str(login),
           "TOOL_PORT": str(port), "TOOL_ADDRESS": "127.0.0.1", "ONLY_THERE": "it's there"}
    resource = {"type": "tool_host", "ssh": f"{getuser()}@127.0.0.1", "port": port, "login": str(login)}
    with subprocess.Popen(["sh", str(ENTRYPOINT)], env=env) as server:
        deadline = time.monotonic() + 10
        while ToolHost(resource).missing() and time.monotonic() < deadline:
            time.sleep(0.05)
        yield resource
        server.terminate()


def running(marker: Path) -> bool:
    """Whether the process whose id is in ``marker`` runs."""
    try:
        os.kill(int(marker.read_text()), 0)
    except ProcessLookupError:
        return False
    return True


def stops(marker: Path) -> bool:
    deadline = time.monotonic() + 5
    while running(marker) and time.monotonic() < deadline:
        time.sleep(0.05)
    return not running(marker)


def test_build_and_flash_on_a_tool_host(env, tools, tmp_path, state_dir):
    """probe-rs is only on the tool host's PATH: the same target flashes there and not here."""
    root = tmp_path / "profiles"
    shutil.copytree(REPO_PROFILES, root)
    path = root / "benches" / "dummy.yaml"
    bench = yaml.safe_load(path.read_text())
    bench["resources"]["tools"] = tools
    path.write_text(yaml.safe_dump(bench))
    path = root / "targets" / "dummy-device.yaml"
    target = yaml.safe_load(path.read_text())
    target["capabilities"]["build"]["runs_on"] = "tools"
    target["capabilities"]["flash"] = {"driver": "probe-rs", "resource": "probe", "runs_on": "tools"}
    path.write_text(yaml.safe_dump(target))
    lab = Lab(root, env=env, state_dir=state_dir, holder="test-lab")
    try:
        described = lab.describe_target("dummy-device").data["capabilities"]
        assert (described["flash"]["selected"], described["flash"]["runs_on"]) == ("probe-rs", "tools"), described
        built = lab.build("dummy-device", "v2")
        assert built.ok, built
        flashed = lab.flash("dummy-device", wait_s=5)
        assert flashed.ok and flashed.data["running"], flashed
        assert lab.device_call("dummy-device", "get_version", via="rest").data["result"]["fw"] == "2.0.0"
        assert lab.bench_status("dummy-device").data["benches"]["dummy"]["tools"]["status"] == "ok"
        corrupt = tmp_path / "corrupt.hex"
        corrupt.write_text(":00000001FF\n")
        assert lab.flash("dummy-device", str(corrupt)).error["code"] == "tool_failed"
    finally:
        lab.close()

    del target["capabilities"]["flash"]["runs_on"]
    path.write_text(yaml.safe_dump(target))
    lab = Lab(root, env=env, state_dir=state_dir, holder="test-lab")
    try:
        assert "not found on PATH" in str(lab.describe_target("dummy-device").data["capabilities"]["flash"])
    finally:
        lab.close()


def test_commands_arrive_unchanged(tools, tmp_path):
    host = ToolHost(tools)
    odd = ["a b", "it's", '"$HOME"', "*", "", "ä\nb", "-n"]
    script = "import json,os,sys; print(json.dumps([sys.argv[1:], os.getcwd(), os.environ['X'], os.environ['ONLY_THERE']]))"
    cwd = tmp_path / "with space"
    cwd.mkdir()
    done = host.run([sys.executable, "-c", script, *odd], cwd=cwd, env={"X": "1 2"}, timeout=10)
    assert json.loads(done.stdout) == [odd, str(cwd.resolve()), "1 2", "it's there"], done
    done = host.run("echo out; echo err >&2; exit 255", timeout=10)
    assert (done.returncode, done.stdout) == (255, "out\nerr\n")


def test_a_command_is_stopped_with_its_children(tools, tmp_path):
    """No tool keeps running, and holding a serial port, after the timeout or once EmbeddedRig is
    gone: not the command, not what it started, not one that ignores the first signal."""
    script = f"trap '' TERM; echo started; sleep 60 & echo $! > {tmp_path}/child; echo $$ > {tmp_path}/pid; wait; sleep 60"
    start = time.monotonic()
    with pytest.raises(subprocess.TimeoutExpired) as caught:
        ToolHost(tools).run(script, timeout=1)
    assert "started" in caught.value.stdout and time.monotonic() - start < 9
    assert stops(tmp_path / "pid") and stops(tmp_path / "child")

    (tmp_path / "pid").unlink()
    code = ("import sys, json; from embeddedrig.bench.tool_host import ToolHost\n"
            "ToolHost(json.loads(sys.argv[1])).run(sys.argv[2], timeout=60)")
    client = subprocess.Popen([sys.executable, "-c", code, json.dumps(tools), script])
    deadline = time.monotonic() + 10
    while not (tmp_path / "pid").exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    time.sleep(0.1)
    client.kill()
    client.wait()
    assert stops(tmp_path / "pid") and stops(tmp_path / "child")


def test_reasons(tools, tmp_path):
    assert "'no-such-tool' not found on tool host" in ToolHost(tools).missing("no-such-tool")
    gone = ToolHost({**tools, "port": 1})
    assert "not reachable" in gone.missing() and "refused" in gone.missing()
    stranger = tmp_path / "stranger"
    shutil.copytree(tools["login"], stranger)
    (stranger / "id_ed25519").unlink()
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", stranger / "id_ed25519"], check=True)
    assert "Permission denied" in ToolHost({**tools, "login": str(stranger)}).missing()
