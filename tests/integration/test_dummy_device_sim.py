"""The simulator through its wire interfaces (probe socket, console pty), and the dummy
backend driving it."""

from __future__ import annotations

import base64
import json
import socket

from helpers import Pty

from embedmcp.bench.backends.dummy import DummyBackend
from embedmcp.core.host import HostContext
from embedmcp.simulators.dummy_device.cli import main as sim_cli
from embedmcp.simulators.dummy_device.image import build_image, parse_image


def probe(port: int, **req) -> dict:
    with socket.create_connection(("127.0.0.1", port), timeout=2) as s:
        s.sendall(json.dumps(req).encode() + b"\n")
        return json.loads(s.makefile().readline())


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


def test_dummy_backend_flashes_and_resets_the_simulator(sim, tmp_path):
    config = {"resource": {"host": "127.0.0.1", "port": str(sim.probe.port)}}
    assert DummyBackend.check_available(HostContext.current(), config) is None
    backend = DummyBackend(config, HostContext.current())
    con = Pty(sim.env()["DUMMY_DEVICE_CONSOLE_PTY"])
    a, b = tmp_path / "a.bin", tmp_path / "b.bin"
    a.write_bytes(build_image("1.5.0"))
    b.write_bytes(build_image("1.6.0"))

    report = backend.flash(a)
    assert report.verified and backend.matches(a) is True and backend.matches(b) is False
    backend.reset("hard")
    con.expect(r"ready \(fw 1\.5\.0\)")
    backend.reset("halt")
    assert probe(sim.probe.port, cmd="info")["state"] == "halted"

    sim.stop()
    reason = DummyBackend.check_available(HostContext.current(), config)
    assert reason and "not reachable" in reason
