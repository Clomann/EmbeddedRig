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
import socket
import tempfile
import urllib.request
from pathlib import Path

import pytest
from helpers import REPO_PROFILES

from embedmcp.core.lab import Lab

pytestmark = pytest.mark.renode

TARGET = "zephyr-shell-renode"
IMAGE_URL = (
    "https://dl.antmicro.com/projects/renode/"
    "bl072z_lrwan1--zephyr-shell_module_lpuart.elf-s_1197384-aea9caa07fddc35583bd09cb47563a11a2f90935"
)
PROMPT = r"uart:~\$"
VERSION = r"Zephyr version \S+\r?\n"  # up to the line end: output arrives in pieces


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
        s.sendall(b"+$?#3f")  # why did the target stop
        reply = b""
        while not re.search(rb"\$[^#]*#[0-9a-f]{2}", reply):
            reply += s.recv(1024)
        assert re.search(rb"\$[ST][0-9a-f]{2}", reply), reply
        s.sendall(b"+$D#44")  # detach
    assert lab.reset(TARGET, "hard").ok
    _shell(lab, "kernel version", VERSION)

    # only ELF and HEX images
    bin_image = image.with_suffix(".bin")
    bin_image.write_bytes(b"\0" * 16)
    refused = lab.flash(TARGET, image=str(bin_image))
    assert refused.error["code"] == "invalid_argument"
