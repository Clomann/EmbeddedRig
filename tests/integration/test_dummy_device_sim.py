"""The simulator on its own, through its wire interfaces only: probe socket and console pty."""

from __future__ import annotations

import base64
import json
import os
import re
import select
import socket
import time
import tty

import pytest

from embedmcp.simulators.dummy_device import DummyDeviceSimulator
from embedmcp.simulators.dummy_device.cli import main as sim_cli
from embedmcp.simulators.dummy_device.image import build_image, parse_image


class Pty:
    def __init__(self, path: str) -> None:
        self.fd = os.open(path, os.O_RDWR | os.O_NOCTTY)
        tty.setraw(self.fd)
        self.buf = ""

    def expect(self, pattern: str, timeout: float = 2.0) -> re.Match:
        deadline = time.monotonic() + timeout
        while True:
            m = re.search(pattern, self.buf)
            if m:
                self.buf = self.buf[m.end() :]
                return m
            left = deadline - time.monotonic()
            if left <= 0:
                raise AssertionError(f"{pattern!r} not seen; got {self.buf[-300:]!r}")
            if select.select([self.fd], [], [], left)[0]:
                self.buf += os.read(self.fd, 4096).decode(errors="replace")

    def send(self, text: str) -> None:
        os.write(self.fd, text.encode())


def probe(port: int, **req) -> dict:
    with socket.create_connection(("127.0.0.1", port), timeout=2) as s:
        s.sendall(json.dumps(req).encode() + b"\n")
        return json.loads(s.makefile().readline())


@pytest.fixture
def sim():
    with DummyDeviceSimulator() as s:
        yield s


def test_boot_flash_shell_and_bad_image(sim):
    con = Pty(sim.env()["DUMMY_DEVICE_CONSOLE_PTY"])
    con.expect(r"dummy-device ready \(fw 0\.9\.0\)")

    # A/B: flash a new build, the boot log and the shell report the new version
    image = build_image("1.2.3")
    reply = probe(sim.probe.port, cmd="flash", data=base64.b64encode(image).decode())
    assert reply["ok"] and reply["state"] == "halted"
    assert probe(sim.probe.port, cmd="reset", kind="hard")["ok"]
    con.expect(r"image ok: fw 1\.2\.3")
    con.expect(r"ready \(fw 1\.2\.3\)\r\n> ")
    con.send("version\r")
    con.expect(r"fw=1\.2\.3 hw=1")
    con.send("bogus\r")
    con.expect(r"ERR 1 unknown command 'bogus'")
    assert probe(sim.probe.port, cmd="info")["version"] == "1.2.3"

    # a corrupt image stays in the bootloader
    bad = bytearray(image)
    bad[-1] ^= 0xFF
    probe(sim.probe.port, cmd="flash", data=base64.b64encode(bytes(bad)).decode())
    probe(sim.probe.port, cmd="reset")
    con.expect(r"no valid image: crc mismatch")
    con.expect(r"waiting in bootloader")
    info = probe(sim.probe.port, cmd="info")
    assert info["state"] == "bootloader" and info["boot_error"] == "crc mismatch"
    assert probe(sim.probe.port, cmd="nope") == {"ok": False, "error": "unknown command 'nope'"}


def test_image_cli(tmp_path, capsys):
    out = tmp_path / "build" / "fw.bin"
    assert sim_cli(["image", "--out", str(out), "--version", "2.0.0"]) == 0
    assert parse_image(out.read_bytes()).version == "2.0.0"
    assert sim_cli(["image", "--out", str(out), "--version", ""]) == 2
    assert "invalid version" in capsys.readouterr().err
