"""The renode backend on Zephyr's shell_module in a running Renode (M8 stage 1).

Needs ``--run-renode`` and a Renode with its monitor at ``RENODE_HOST`` (default 127.0.0.1,
port ``RENODE_MONITOR_PORT``, 1234). Renode must read the image at the same path as this test:
``RENODE_SHARED_DIR`` names a directory both see (default: a temporary one, for a local
Renode). The image is the one Renode's own tests pin (size and SHA-1 are in its name).
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import socket
import tempfile
import time
import urllib.request
from pathlib import Path

import pytest
from helpers import REPO_PROFILES

from embeddedrig.bench.backends.renode import _Monitor
from embeddedrig.core.lab import Lab

pytestmark = pytest.mark.renode

TARGET = "zephyr-shell-renode"
IMAGE_URL = (
    "https://dl.antmicro.com/projects/renode/"
    "bl072z_lrwan1--zephyr-shell_module_lpuart.elf-s_1197384-aea9caa07fddc35583bd09cb47563a11a2f90935"
)
PROMPT = r"uart:~\$"
VERSION = r"Zephyr version \S+\r?\n"  # up to the line end: output arrives in pieces
UNUSED_RAM = 0x20004000  # a RAM word this image leaves alone, from boot on


@pytest.fixture(scope="module")
def image() -> Path:
    return shell_module_image()


def shell_module_image() -> Path:
    """The pinned image, downloaded once into the directory Renode shares."""
    shared = Path(os.environ.get("RENODE_SHARED_DIR") or tempfile.gettempdir())
    path = shared / "zephyr-shell_module-lpuart.elf"
    size, sha1 = IMAGE_URL.rsplit("-s_", 1)[1].split("-")
    if not path.exists() or hashlib.sha1(path.read_bytes()).hexdigest() != sha1:
        with urllib.request.urlopen(IMAGE_URL, timeout=60) as response:
            data = response.read()
        assert len(data) == int(size) and hashlib.sha1(data).hexdigest() == sha1, "pinned image changed"
        path.write_bytes(data)
    return path


@pytest.fixture
def renode_lab(state_dir):
    env = {k: v for k, v in os.environ.items() if k.startswith("RENODE_")}
    lab = Lab(REPO_PROFILES, env=env, state_dir=state_dir, holder="test-renode")
    yield lab
    lab.close()


def _ready(lab: Lab) -> None:
    """Wait for the shell: an empty line answers with a prompt once it takes input."""
    for _ in range(5):
        assert lab.console_send(TARGET, "").ok
        if lab.console_expect(TARGET, PROMPT, 1).ok:
            return
    raise AssertionError("the shell never showed its prompt")


def _shell(lab: Lab, command: str, reply: str) -> str:
    _ready(lab)
    assert lab.console_send(TARGET, command).ok
    result = lab.console_expect(TARGET, reply, 5)
    assert result.ok, result.summary
    return result.data["match"]


def test_flash_reset_and_shell_over_renode(renode_lab, image):
    lab = renode_lab
    flashed = lab.flash(TARGET, image=str(image))
    assert flashed.ok, flashed.summary
    assert not flashed.warnings, flashed.warnings  # the console was open before the flash
    assert "Zephyr version 2.6.99" in _shell(lab, "kernel version", VERSION)

    # a hard reset reboots the same image: the shell comes back and answers
    assert lab.reset(TARGET, "hard").ok
    _shell(lab, "kernel version", VERSION)

    # halted, the CPU sends nothing and answers nothing until the next reset
    assert lab.reset(TARGET, "halt").ok
    assert lab.console_send(TARGET, "kernel version").ok
    assert not lab.console_expect(TARGET, r"Zephyr version", 1.5).ok
    assert lab.reset(TARGET, "hard").ok
    _shell(lab, "kernel version", VERSION)

    # an external debugger finds Renode's GDB server where target_describe says, and it answers
    gdb = lab.describe_target(TARGET).data["gdb"]
    host, port = gdb["address"].rsplit(":", 1)
    with socket.create_connection((host, int(port)), timeout=5) as s:
        for _ in range(3):  # like GDB, ask again: Renode sometimes loses the start of its first answer
            s.sendall(b"+$?#3f")  # why did the target stop
            reply = b""
            while not re.search(rb"#[0-9a-f]{2}", reply):
                reply += s.recv(1024)
            if re.search(rb"\$[ST][0-9a-f]{2}", reply):
                break
        else:
            raise AssertionError(reply)
        s.sendall(b"+$D#44")  # detach
    assert lab.reset(TARGET, "hard").ok
    _shell(lab, "kernel version", VERSION)

    # only ELF and HEX images
    bin_image = image.with_suffix(".bin")
    bin_image.write_bytes(b"\0" * 16)
    refused = lab.flash(TARGET, image=str(bin_image))
    assert refused.error["code"] == "invalid_argument"


def _uptime_ms(lab: Lab) -> int:
    return int(re.search(r"Uptime: (\d+) ms", _shell(lab, "kernel uptime", r"Uptime: \d+ ms")).group(1))


def _ram(command: str) -> str:
    address = (os.environ.get("RENODE_HOST") or "127.0.0.1", int(os.environ.get("RENODE_MONITOR_PORT") or 1234))
    with _Monitor(address, 60, "STM32L072", None, []) as monitor:
        return monitor.run(command)


def test_power_off_and_on_over_renode(renode_lab, image):
    """Off halts the machine's CPUs; on boots it again from its flash, without what was in RAM."""
    lab = renode_lab
    assert lab.flash(TARGET, image=str(image)).ok
    assert lab.describe_target(TARGET).data["capabilities"]["power"]["selected"] == "renode"
    _shell(lab, "kernel version", VERSION)
    time.sleep(2)
    before = _uptime_ms(lab)

    # without power the shell answers nothing
    off = lab.power(TARGET, "off")
    assert off.ok and off.data["state"] == "off", off.summary
    assert lab.console_send(TARGET, "kernel version").ok
    assert not lab.console_expect(TARGET, r"Zephyr version", 1.5).ok

    # with power it boots: the first prompt, and the uptime starts over
    on = lab.power(TARGET, "on")
    assert on.ok and on.data["state"] == "on", on.summary
    assert lab.console_expect(TARGET, PROMPT, 10).ok
    after = _uptime_ms(lab)
    assert after < before
    assert lab.power(TARGET, "on").data["state"] == "on"  # already on: no reboot
    assert _uptime_ms(lab) >= after

    # a reset keeps RAM, as on a board; a power cut doesn't
    _ram(f"sysbus WriteDoubleWord {UNUSED_RAM:#x} 0xC0FFEE01")
    assert lab.reset(TARGET, "hard").ok
    _shell(lab, "kernel version", VERSION)
    assert _ram(f"sysbus ReadDoubleWord {UNUSED_RAM:#x}") == "0xC0FFEE01"
    cycled = lab.power(TARGET, "cycle", off_time_s=0.5)
    assert cycled.ok and cycled.data["state"] == "on", cycled.summary
    assert lab.console_expect(TARGET, PROMPT, 10).ok
    _shell(lab, "kernel version", VERSION)
    assert _ram(f"sysbus ReadDoubleWord {UNUSED_RAM:#x}") == "0x00000000"


def test_ensure_image_and_erase_over_renode(state_dir, tmp_path, image):
    """ensure_image skips a flash the machine holds and flashes one the firmware changed; an
    erase leaves the erased value where the image doesn't reach."""
    root = tmp_path / "profiles"
    shutil.copytree(REPO_PROFILES, root)
    profile = root / "targets" / f"{TARGET}.yaml"
    profile.write_text(
        profile.read_text()
        + f"\nstates:\n  app:\n    - flash.ensure_image: {{ image: '{image}' }}\n"
        + "\nsafety:\n  allow: [flash.erase_all]\n"
    )
    env = {k: v for k, v in os.environ.items() if k.startswith("RENODE_")}
    lab = Lab(root, env=env, state_dir=state_dir, holder="test-renode")
    try:
        beyond = 0x08020000  # flash the 53 KB image doesn't reach; Renode's flash reads 0 there
        _ram(f"sysbus WriteDoubleWord {beyond:#x} 0x12345678")
        flashed = lab.flash(TARGET, image=str(image), erase=True, confirm=True)
        assert flashed.ok, flashed.summary
        assert _ram(f"sysbus ReadDoubleWord {beyond:#x}") == "0xFFFFFFFF"
        _shell(lab, "kernel version", VERSION)

        def flashed_again() -> bool:
            ensured = lab.ensure_state(TARGET, "app", force=True)
            assert ensured.ok, ensured.summary
            return not {s["step"]: s["skipped"] for s in ensured.data["steps"]}["flash.ensure_image"]

        assert not flashed_again()  # the machine holds the image
        _ram("sysbus WriteDoubleWord 0x08000100 0xDEADBEEF")  # as if the firmware wrote its flash
        assert flashed_again()
        assert not flashed_again()
        _shell(lab, "kernel version", VERSION)
    finally:
        lab.close()
