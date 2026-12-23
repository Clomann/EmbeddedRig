"""A/B: the dummy firmware in Renode against the Python dummy device simulator (M8 stage 2).

The same scenario runs on the target ``dummy-device`` (the simulator) and on
``dummy-firmware-renode`` (the Zephyr firmware from the repo EmbeddedMCP-Renode-Dummy-Firmware
in a running Renode), and both must give the same results. This is the evidence that the
firmware implements the simulator's contract. So far over the UARTs: console and test API.
A second scenario runs the firmware next to Zephyr's ``shell_module`` (``test_renode.py``) in
one Renode: each target selects its own machine.

Needs ``--run-renode``, a Renode at ``RENODE_HOST`` as for ``test_renode.py``, and the
firmware's ELF in ``DUMMY_FIRMWARE_ELF`` (a local build until the firmware has releases to pin).
Renode must read the image at the same path: ``RENODE_SHARED_DIR`` names a directory both see.
"""

from __future__ import annotations

import os
import re
import shutil
import tempfile
import time
from pathlib import Path
from typing import Any

import pytest
from helpers import REPO_PROFILES
from test_renode import TARGET as SHELL
from test_renode import VERSION as SHELL_VERSION
from test_renode import _shell, shell_module_image

from embedmcp.core.lab import Lab
from embedmcp.simulators.dummy_device import DummyDeviceSimulator

pytestmark = pytest.mark.renode

FIRMWARE = "dummy-firmware-renode"
SIMULATOR = "dummy-device"
VERSION_MARKER = rb"DUMMYFW_VERSION=([0-9A-Za-z.+-]+)"


@pytest.fixture(scope="module")
def firmware_image() -> Path:
    source = os.environ.get("DUMMY_FIRMWARE_ELF")
    if not source:
        pytest.skip("set DUMMY_FIRMWARE_ELF to the dummy firmware's ELF")
    shared = Path(os.environ.get("RENODE_SHARED_DIR") or tempfile.gettempdir())
    path = shared / "dummy-firmware.elf"
    if Path(source).resolve() != path.resolve():
        shutil.copyfile(source, path)
    return path


@pytest.fixture(scope="module")
def version(firmware_image) -> str:
    m = re.search(VERSION_MARKER, firmware_image.read_bytes())
    assert m, "the image has no version marker"
    return m.group(1).decode()


@pytest.fixture(scope="module")
def shell_image() -> Path:
    return shell_module_image()


@pytest.fixture
def firmware_lab(state_dir, firmware_image):
    env = {k: v for k, v in os.environ.items() if k.startswith("RENODE_")}
    lab = Lab(REPO_PROFILES, env=env, state_dir=state_dir / "fw", holder="test-dummy-firmware")
    flashed = lab.flash(FIRMWARE, image=str(firmware_image))
    assert flashed.ok and not flashed.warnings, flashed
    yield lab
    lab.close()


@pytest.fixture
def simulator_lab(state_dir, version):
    with DummyDeviceSimulator(fw_version=version) as sim:
        lab = Lab(REPO_PROFILES, env=sim.env(), state_dir=state_dir / "sim", holder="test-dummy-firmware")
        yield lab
        lab.close()


def _call(lab: Lab, target: str, op: str, **args: Any) -> Any:
    out = lab.device_call(target, op, args=args or None, via="test_api")
    assert out.ok, out.summary
    return out.data["result"]


def _console(lab: Lab, target: str, command: str, reply: str) -> str:
    assert lab.console_send(target, command).ok
    out = lab.console_expect(target, reply + r"\r\n> ", 5)
    assert out.ok, out.summary
    return out.data["groups"]["1"] if out.data["groups"] else out.data["match"].strip()


def scenario(lab: Lab, target: str) -> dict[str, Any]:
    """Boot, console, test API reads and commands, and measurement events; returns what a
    test can compare between the two targets."""
    seen: dict[str, Any] = {}
    assert lab.reset(target, "hard").ok
    banner = lab.console_expect(target, r"dummy-device ready \(fw (\S+)\)\r\n> ", 10)
    assert banner.ok, banner.summary
    seen["banner"] = banner.data["groups"]["1"]

    seen["console_help"] = _console(lab, target, "help", r"(commands: [^\r]*)")
    seen["console_version"] = _console(lab, target, "version", r"(fw=\S+ hw=\d+)")
    _console(lab, target, "status", r"state=running uptime=\d+\.\d boots=\d+")
    seen["console_unknown"] = _console(lab, target, "nope", r"(ERR \d+ [^\r]*)")

    seen["version"] = _call(lab, target, "get_version")
    status = _call(lab, target, "get_status")
    assert isinstance(status.pop("uptime_s"), int)
    seen["status"] = status

    assert lab.device_events(target, "measurement").ok  # starts collecting
    assert _call(lab, target, "set_mode", mode="measure") is None
    seen["mode_measure"] = _call(lab, target, "get_status")["mode"]
    # One every 0.2 s of the device's time. Renode's virtual time can run slower than the
    # wall clock (right after a reset it warms up), so wait with a deadline instead of a sleep.
    events: list[dict[str, Any]] = []
    deadline = time.monotonic() + 5
    while len(events) < 3 and time.monotonic() < deadline:
        time.sleep(0.2)
        events += lab.device_events(target, "measurement").data["events"]
    assert len(events) >= 3, events
    seen["event"] = events[0]["data"]
    assert _call(lab, target, "set_mode", mode="idle") is None
    time.sleep(0.5)
    lab.device_events(target, "measurement")
    time.sleep(0.5)
    seen["events_idle"] = lab.device_events(target, "measurement").data["events"]

    lab.iface_receive(target, "test_api", timeout=0)
    assert lab.iface_send(target, "test_api", "mode turbo\r\nfly\r\n\r\n").ok
    raw = ""
    deadline = time.monotonic() + 3
    while raw.count("> ") < 3 and time.monotonic() < deadline:
        raw += lab.iface_receive(target, "test_api", timeout=0.5).data["text"]
    seen["raw_errors"] = raw
    return seen


def test_firmware_and_simulator_agree_over_the_uarts(firmware_lab, simulator_lab, version):
    firmware = scenario(firmware_lab, FIRMWARE)
    simulator = scenario(simulator_lab, SIMULATOR)
    assert firmware == simulator
    assert firmware["banner"] == version and firmware["version"] == {"fw": version, "hw": 1}
    assert firmware["status"] == {"mode": "idle", "temp_c": 21, "hum_pct": 40}
    assert firmware["event"] == {"temp": 21, "hum": 40} and firmware["events_idle"] == []
    assert firmware["raw_errors"] == "ERR 2 invalid mode 'turbo'\r\n> ERR 1 unknown command 'fly'\r\n> > "


def test_firmware_and_shell_module_share_one_renode(firmware_lab, shell_image, version):
    """Two targets, two machines in one Renode. Both lease the bench's Renode, so one target at
    a time; each operation acts on its own target's machine."""
    lab = firmware_lab
    assert lab.release(FIRMWARE).ok
    assert lab.flash(SHELL, image=str(shell_image)).ok
    _shell(lab, "kernel version", SHELL_VERSION)
    assert lab.release(SHELL).ok

    # the firmware's machine kept running: it answers at once, and resets on its own
    assert _call(lab, FIRMWARE, "get_version") == {"fw": version, "hw": 1}
    assert lab.reset(FIRMWARE, "hard").ok
    assert lab.console_expect(FIRMWARE, r"dummy-device ready", 10).ok
    assert lab.release(FIRMWARE).ok

    # and the shell's machine kept running through that reset
    _shell(lab, "kernel version", SHELL_VERSION)
    assert lab.reset(SHELL, "hard").ok
    _shell(lab, "kernel version", SHELL_VERSION)
