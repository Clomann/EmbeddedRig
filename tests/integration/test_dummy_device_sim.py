"""The simulator through its wire interfaces (probe socket, console pty), and the dummy
backend driving it."""

from __future__ import annotations

import base64
import hashlib
import json
import socket
import subprocess
import time
import urllib.error
import urllib.request

import pytest
from helpers import Pty

from embeddedrig.bench.backends.dummy import DummyBackend
from embeddedrig.core.host import HostContext
from embeddedrig.simulators.dummy_device.cli import main as sim_cli
from embeddedrig.simulators.dummy_device.image import build_image, parse_image


def probe(port: int, **req) -> dict:
    with socket.create_connection(("127.0.0.1", port), timeout=2) as s:
        s.sendall(json.dumps(req).encode() + b"\n")
        return json.loads(s.makefile().readline())


def test_boot_flash_shell_and_bad_image(sim):
    con = Pty(sim.env()["DUMMY_DEVICE_CONSOLE_PTY"])
    assert probe(sim.probe.port, cmd="reset", kind="hard")["ok"]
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


def test_fake_tools_flash_through_the_probe_port(sim, tmp_path):
    bindir = sim.install_fake_tools(tmp_path / "bin")
    image = tmp_path / "fw.bin"
    image.write_bytes(build_image("3.0.0"))

    def run(tool: str, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run([str(bindir / tool), *args], capture_output=True, text=True, check=False)

    bad = run("probe-rs", "download", "--chip", "STM32X", "--binary-format", "bin", str(image))
    assert bad.returncode == 1 and "chip 'STM32X' not found" in bad.stderr
    no_address = run("probe-rs", "download", "--chip", "DUMMY0001", "--binary-format", "bin", str(image))
    assert no_address.returncode == 1 and "flash base address" in no_address.stderr
    ok = run("probe-rs", "download", "--chip", "DUMMY0001", "--binary-format", "bin",
             "--base-address", "0x08000000", str(image))
    assert ok.returncode == 0, ok.stderr
    assert probe(sim.probe.port, cmd="info")["flash_sha256"] == hashlib.sha256(image.read_bytes()).hexdigest()

    ocd = run("openocd", "-f", "interface/dummy.cfg", "-c", "init", "-c", f"verify_image {{{image}}} 0x08000000",
              "-c", "reset halt", "-c", "shutdown")
    assert ocd.returncode == 0, ocd.stderr
    assert probe(sim.probe.port, cmd="info")["state"] == "halted"
    assert run("openocd", "-f", "x.cfg", "-c", "bogus").stderr.strip() == 'Error: invalid command name "bogus"'
    calls = [json.loads(line) for line in (bindir / "calls.jsonl").read_text().splitlines()]
    assert [c["tool"] for c in calls] == ["probe-rs"] * 3 + ["openocd"] * 2


def http(sim, method: str, path: str, body: dict | bytes | None = None) -> tuple[int, dict | None]:
    data = body if isinstance(body, bytes) or body is None else json.dumps(body).encode()
    req = urllib.request.Request(f"http://127.0.0.1:{sim.rest.port}{path}", data=data, method=method)
    try:
        with urllib.request.urlopen(req, timeout=2) as resp:
            raw = resp.read()
            return resp.status, json.loads(raw) if raw else None
    except urllib.error.HTTPError as err:
        return err.code, json.loads(err.read())


def test_rest_and_test_api_share_the_app_state(sim):
    api = Pty(sim.env()["DUMMY_DEVICE_API_PTY"])

    assert http(sim, "GET", "/api/version") == (200, {"firmware": "0.9.0", "hw_rev": 1})
    api.send("version\r\n")
    api.expect(r"^fw=0\.9\.0 hw=1\r\n> ")

    # a mode set over REST shows over serial, and measure mode sends events
    assert http(sim, "PUT", "/api/mode", {"mode": "measure"}) == (204, None)
    api.send("status\r\n")
    api.expect(r"mode=measure uptime_s=\d+ temp_c=21 hum_pct=40\r\n> ")
    api.expect(r"EVT meas t=21 h=40\r\n")
    api.send("mode idle\r\n")
    api.expect(r"OK\r\n> ")
    assert http(sim, "GET", "/api/status")[1]["mode"] == "idle"

    assert http(sim, "PUT", "/api/mode", {"mode": "turbo"}) == (400, {"error": "invalid mode 'turbo'"})
    api.send("mode turbo\r\n")
    api.expect(r"ERR 2 invalid mode 'turbo'\r\n> ")
    api.send("fly\r\n")
    api.expect(r"ERR 1 unknown command 'fly'")

    # a halted device does not answer
    probe(sim.probe.port, cmd="halt")
    with pytest.raises((urllib.error.URLError, ConnectionError)):
        http(sim, "GET", "/api/health")


def test_update_over_the_iap_endpoints(sim):
    """The sniffer-shaped update flow: a bad image is reported, a good one boots after apply."""
    assert http(sim, "GET", "/iap/apply")[1] == {"ok": False, "reason": "image_not_verified"}
    http(sim, "PUT", "/api/mode", {"mode": "measure"})
    assert http(sim, "GET", "/iap/prepare")[1] == {"ok": False, "reason": "logger_running"}
    http(sim, "PUT", "/api/mode", {"mode": "idle"})

    bad = bytearray(build_image("1.1.0"))
    bad[-1] ^= 0xFF
    assert http(sim, "GET", "/iap/prepare")[1] == {"ok": True, "reason": "slot_erased"}
    assert http(sim, "POST", "/iap/upload", bytes(bad))[0] == 200
    status = http(sim, "GET", "/iap/status")[1]
    assert (status["verify_state"], status["error_reason"], status["apply_ready"]) == ("error", "verify", False)

    http(sim, "GET", "/iap/prepare")
    assert http(sim, "POST", "/iap/upload", build_image("1.1.0"))[0] == 200
    assert http(sim, "GET", "/iap/status")[1]["apply_ready"] is True
    assert http(sim, "GET", "/iap/apply")[1] == {"ok": True, "reason": "reboot_requested"}
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        try:
            if http(sim, "GET", "/api/version")[1]["firmware"] == "1.1.0":
                break
        except (urllib.error.URLError, ConnectionError):
            pass
        time.sleep(0.05)
    assert sim.device.image.version == "1.1.0"
