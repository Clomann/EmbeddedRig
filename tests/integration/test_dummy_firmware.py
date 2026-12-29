"""A/B: the dummy firmware in Renode against the Python dummy device simulator (M8 stage 2).

The same scenario runs on the target ``dummy-device`` (the simulator) and on
``dummy-firmware-renode`` (the Zephyr firmware from the repo EmbeddedMCP-Renode-Dummy-Firmware
in a running Renode), and both must give the same results. This is the evidence that the
firmware implements the simulator's contract: console and test API over the UARTs, and REST.
A second scenario runs the firmware next to Zephyr's ``shell_module`` (``test_renode.py``) in
one Renode: each target selects its own machine.

Needs ``--run-renode`` and a Renode at ``RENODE_HOST`` as for ``test_renode.py``. The image is
the firmware's pinned release (version and SHA-256 below): its HEX file with MCUboot and the
application, in the machine from the same release's Renode script (the target profile). Renode
must read the image at the same path: ``RENODE_SHARED_DIR`` names a directory both see.
For REST, Renode's host needs the TAP device ``tap0`` (192.0.2.2/24) and a TCP port
``RENODE_HTTP_PORT`` (default 8080) that forwards to the firmware's 192.0.2.1:80.

The update (step 3, MCUboot) runs the same scenario on both targets too, by default with the
release's own signed image: the version stays, but the image goes the whole way, from the upload
to MCUboot's copy. ``DUMMY_FIRMWARE_UPDATE`` names the signed image of a build with another
version, for an update from A to B.

Power cuts during the update run on the firmware only: the Python simulator has no power
control, by design. The target's ``power`` pauses the Renode machine and boots it again with its
RAM cleared and its flash as it was, once while the image streams in and once while MCUboot
copies it.

The real embedded-debugger-mcp debugs the firmware through Renode's GDB server for its machine
(port ``RENODE_FW_GDB_PORT``, default 3334), with the release's ELF for the symbols: the binary
from ``PATH``, or ``EMBEDDED_DEBUGGER_MCP`` (its path; built in third_party/embedded-debugger-mcp).

While working on the firmware, a local build replaces the release: ``DUMMY_FIRMWARE_HEX`` (the
flash image) with ``DUMMY_FIRMWARE_RESC`` (that build's ``renode/dummy.resc``), or
``DUMMY_FIRMWARE_ELF`` for a build without MCUboot (no update then); ``DUMMY_FIRMWARE_APP_ELF``
names the application's ELF for the debugger. Use a fresh Renode: a machine that exists keeps
the script it was created from.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import tempfile
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
from helpers import REPO_PROFILES
from test_renode import TARGET as SHELL
from test_renode import VERSION as SHELL_VERSION
from test_renode import _shell, shell_module_image

from embeddedrig.core.lab import Lab
from embeddedrig.device.updaters.base import PHASES
from embeddedrig.simulators.dummy_device import DummyDeviceSimulator
from embeddedrig.simulators.dummy_device.image import build_image

pytestmark = pytest.mark.renode

FIRMWARE = "dummy-firmware-renode"
SIMULATOR = "dummy-device"
VERSION_MARKER = rb"DUMMYFW_VERSION=([0-9A-Za-z.+-]+)"
RELEASE = "0.3.0"  # a new release is a pin bump: version and SHA-256s from its SHA256SUMS,
# and the Renode script's URL in the target profile
RELEASE_URL = "https://github.com/Clomann/EmbeddedMCP-Renode-Dummy-Firmware/releases/download/v{version}/{name}"
RELEASE_SHA256 = {
    "hex": "5aebd77a02b2ec088ae8d0c8740e4003e5cc985d658529fe31d923e8c5f83a4b",  # flash image
    "signed.bin": "8631eb05324fd0410aa5f712a8b98c2303550bdc8e796ff3d1cdae30fb104d20",  # update image
    "elf": "737fa486454d23543076536624832ca18fd0f416c5a9b17de98a24eb6edd2423",  # the application's symbols
}
UPLOAD = PHASES.index("upload")  # its place in device_update's progress


def _shared(name: str, source: str | None = None) -> Path:
    """``name`` in the directory Renode shares, copied from ``source`` if given."""
    path = Path(os.environ.get("RENODE_SHARED_DIR") or tempfile.gettempdir()) / name
    if source is not None and Path(source).resolve() != path.resolve():
        shutil.copyfile(source, path)
    return path


def _release(kind: str) -> Path:
    """The pinned release's file of ``kind`` (``hex``, ``signed.bin``), in the directory Renode
    shares; downloaded once and checked against its SHA-256."""
    name = f"dummy-firmware-{RELEASE}.{kind}"
    path = _shared(name)
    if not path.exists() or hashlib.sha256(path.read_bytes()).hexdigest() != RELEASE_SHA256[kind]:
        with urllib.request.urlopen(RELEASE_URL.format(version=RELEASE, name=name), timeout=60) as response:
            data = response.read()
        assert hashlib.sha256(data).hexdigest() == RELEASE_SHA256[kind], "the pinned release changed"
        path.write_bytes(data)
    return path


def _image_bytes(path: Path) -> bytes:
    """The bytes of an image file; the data records of an Intel HEX file."""
    if path.suffix.lower() != ".hex":
        return path.read_bytes()
    lines = path.read_text().split()
    return b"".join(bytes.fromhex(line[9:-2]) for line in lines if line[7:9] == "00")


def _version_of(data: bytes) -> str:
    m = re.search(VERSION_MARKER, data)
    assert m, "the image has no version marker"
    return m.group(1).decode()


@pytest.fixture(scope="module")
def firmware_image() -> Path:
    """The pinned release's HEX image (or the local build in ``DUMMY_FIRMWARE_HEX`` or
    ``DUMMY_FIRMWARE_ELF``), in the directory Renode shares."""
    if source := os.environ.get("DUMMY_FIRMWARE_HEX"):
        assert os.environ.get("DUMMY_FIRMWARE_RESC"), "a HEX image needs its machine: DUMMY_FIRMWARE_RESC"
        return _shared("dummy-firmware.hex", source)
    if source := os.environ.get("DUMMY_FIRMWARE_ELF"):
        return _shared("dummy-firmware.elf", source)
    return _release("hex")


@pytest.fixture(scope="module")
def version(firmware_image) -> str:
    return _version_of(_image_bytes(firmware_image))


@pytest.fixture(scope="module")
def shell_image() -> Path:
    return shell_module_image()


@pytest.fixture
def firmware_lab(state_dir, firmware_image):
    env = {k: v for k, v in os.environ.items() if k.startswith("RENODE_")}
    if source := os.environ.get("DUMMY_FIRMWARE_RESC"):
        env["DUMMY_FIRMWARE_RESC"] = f"@{_shared('dummy-firmware.resc', source)}"
    # the debugger's symbols: the release's ELF, or the local build's
    local = os.environ.get("DUMMY_FIRMWARE_HEX") or os.environ.get("DUMMY_FIRMWARE_ELF")
    env["DUMMY_FIRMWARE_APP_ELF"] = os.environ.get("DUMMY_FIRMWARE_APP_ELF") or os.environ.get(
        "DUMMY_FIRMWARE_ELF") or ("" if local else str(_release("elf")))
    lab = Lab(REPO_PROFILES, env=env, state_dir=state_dir / "fw", holder="test-dummy-firmware")
    flashed = lab.flash(FIRMWARE, image=str(firmware_image))
    assert flashed.ok and not flashed.warnings, flashed
    # the console's banner can come before the HTTP server listens: wait until REST answers
    ready = lab.device_wait(FIRMWARE, "get_status", via="rest", timeout_s=30)
    assert ready.ok, ready.summary
    yield lab
    lab.close()


@pytest.fixture
def firmware_url() -> str:
    host = os.environ.get("RENODE_HOST") or "127.0.0.1"
    return f"http://{host}:{os.environ.get('RENODE_HTTP_PORT') or 8080}"


@pytest.fixture
def simulator(version):
    with DummyDeviceSimulator(fw_version=version) as sim:
        yield sim


@pytest.fixture
def simulator_lab(state_dir, simulator):
    lab = Lab(REPO_PROFILES, env=simulator.env(), state_dir=state_dir / "sim", holder="test-dummy-firmware")
    yield lab
    lab.close()


def _call(lab: Lab, target: str, op: str, via: str = "test_api", **args: Any) -> Any:
    out = lab.device_call(target, op, args=args or None, via=via)
    assert out.ok, out.summary
    return out.data["result"]


def _http(url: str, method: str, path: str, body: bytes | None = None) -> tuple[int, str]:
    """A raw request, for the replies the device API doesn't reach (errors)."""
    request = urllib.request.Request(url + path, data=body, method=method)
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            return response.status, response.read().decode()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode()


def _console(lab: Lab, target: str, command: str, reply: str) -> str:
    assert lab.console_send(target, command).ok
    out = lab.console_expect(target, reply + r"\r\n> ", 5)
    assert out.ok, out.summary
    return out.data["groups"]["1"] if out.data["groups"] else out.data["match"].strip()


def scenario(lab: Lab, target: str, url: str) -> dict[str, Any]:
    """Boot, console, test API reads and commands, measurement events, and REST (the device
    at ``url``); returns what a test can compare between the two targets."""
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

    lab.iface_receive(target, "test_api", timeout_s=0)
    assert lab.iface_send(target, "test_api", "mode turbo\r\nfly\r\n\r\n").ok
    raw = ""
    deadline = time.monotonic() + 3
    while raw.count("> ") < 3 and time.monotonic() < deadline:
        raw += lab.iface_receive(target, "test_api", timeout_s=0.5).data["text"]
    seen["raw_errors"] = raw

    seen["rest_version"] = _call(lab, target, "get_version", via="rest")
    assert _call(lab, target, "set_mode", via="rest", mode="sleep") is None
    status = _call(lab, target, "get_status", via="rest")
    assert isinstance(status.pop("uptime_s"), int)
    seen["rest_status"] = status
    assert _call(lab, target, "set_mode", via="rest", mode="idle") is None
    seen["rest_raw"] = [
        _http(url, "GET", "/api/health"),
        _http(url, "PUT", "/api/mode", b'{"mode": "turbo"}'),
        _http(url, "PUT", "/api/mode", b"{}"),
        _http(url, "GET", "/api/nope"),
        _http(url, "GET", "/api/mode"),
        _http(url, "PUT", "/api/version", b"{}"),
    ]
    code, body = _http(url, "PUT", "/api/mode", b"nope")  # the error text is the parser's own
    seen["rest_bad_json"] = code, list(json.loads(body))
    return seen


def test_firmware_and_simulator_agree(firmware_lab, firmware_url, simulator_lab, simulator, version):
    simulator_url = f"http://127.0.0.1:{simulator.env()['DUMMY_DEVICE_HTTP_PORT']}"
    firmware = scenario(firmware_lab, FIRMWARE, firmware_url)
    assert firmware == scenario(simulator_lab, SIMULATOR, simulator_url)
    assert firmware["banner"] == version and firmware["version"] == {"fw": version, "hw": 1}
    assert firmware["status"] == {"mode": "idle", "temp_c": 21, "hum_pct": 40}
    assert firmware["event"] == {"temp": 21, "hum": 40} and firmware["events_idle"] == []
    assert firmware["raw_errors"] == "ERR 2 invalid mode 'turbo'\r\n> ERR 1 unknown command 'fly'\r\n> > "
    assert firmware["rest_version"] == firmware["version"]
    assert firmware["rest_status"] == {"mode": "sleep", "temp_c": 21, "hum_pct": 40}
    assert firmware["rest_raw"] == [
        (200, '{"ok": true}'),
        (400, '{"error": "invalid mode \'turbo\'"}'),
        (400, '{"error": "invalid mode \'None\'"}'),
        (404, '{"error": "no such resource /api/nope"}'),
        (404, '{"error": "no such resource /api/mode"}'),
        (404, '{"error": "no such resource /api/version"}'),
    ]
    assert firmware["rest_bad_json"] == (400, ["error"])


@pytest.fixture
def update_image() -> Path:
    """The signed image to update to: ``DUMMY_FIRMWARE_UPDATE``, else the pinned release's own."""
    if os.environ.get("DUMMY_FIRMWARE_ELF"):
        pytest.skip("DUMMY_FIRMWARE_ELF is a build without MCUboot: no update")
    if source := os.environ.get("DUMMY_FIRMWARE_UPDATE"):
        return Path(source)
    return _release("signed.bin")


def _failure(result) -> tuple[str, str, str]:
    assert result.error is not None, result.summary
    return result.error["code"], result.error["details"]["failed_phase"], result.error["details"]["reason"]


def update_scenario(lab: Lab, target: str, image: Path, tmp: Path) -> dict[str, Any]:
    """A corrupted image, an update while the device measures, then the update to ``image``,
    and a reset after it; returns what a test can compare between the two targets."""
    seen: dict[str, Any] = {}
    assert lab.reset(target, "hard").ok
    assert lab.console_expect(target, r"dummy-device ready", 20).ok
    seen["before"] = _call(lab, target, "get_version", via="rest")

    corrupt = bytearray(image.read_bytes())
    corrupt[len(corrupt) // 2] ^= 0xFF  # in the image's body, which its hash or CRC covers
    (tmp / f"corrupt-{image.name}").write_bytes(corrupt)
    seen["corrupt"] = _failure(lab.device_update(target, str(tmp / f"corrupt-{image.name}")))
    status = lab.update_status(target)
    assert status.ok, status
    state = status.data["state"]
    assert state.pop("upload_received") == state.pop("upload_total") == len(corrupt)
    seen["corrupt_state"] = state

    assert _call(lab, target, "set_mode", via="rest", mode="measure") is None
    seen["measuring"] = _failure(lab.device_update(target, str(image)))
    assert _call(lab, target, "set_mode", via="rest", mode="idle") is None

    updated = lab.device_update(target, str(image))
    assert updated.ok, updated.summary
    seen["update"] = {k: updated.data[k] for k in ("old_version", "new_version", "expected_version")}
    seen["phases"] = list(updated.data["phases_s"])
    seen["after"] = [_call(lab, target, "get_version", via=via) for via in ("rest", "test_api")]
    seen["status_after"] = lab.update_status(target).data

    assert lab.reset(target, "hard").ok  # the new version stays
    assert lab.console_expect(target, r"dummy-device ready", 20).ok
    seen["after_reset"] = _call(lab, target, "get_version", via="rest")
    return seen


def test_update_on_firmware_and_simulator_agree(firmware_lab, update_image, simulator_lab, version, tmp_path):
    new = _version_of(update_image.read_bytes())  # the flash image's own version by default
    simulator_image = tmp_path / "simulator-update.bin"
    simulator_image.write_bytes(build_image(new))
    firmware = update_scenario(firmware_lab, FIRMWARE, update_image, tmp_path)
    assert firmware == update_scenario(simulator_lab, SIMULATOR, simulator_image, tmp_path)
    assert firmware["before"] == {"fw": version, "hw": 1}
    assert firmware["corrupt"] == ("update_failed", "verify", "verify failed: verify")
    assert firmware["corrupt_state"] == {
        "logger_active": False, "upload_state": "ready", "verify_state": "error",
        "verified": False, "apply_ready": False, "error_reason": "verify",
    }
    assert firmware["measuring"] == ("update_failed", "prepare", "prepare refused: logger_running")
    assert firmware["update"] == {"old_version": version, "new_version": new, "expected_version": new}
    assert firmware["phases"] == ["prepare", "upload", "verify", "activate", "reconnect", "check"]
    assert firmware["after"] == [{"fw": new, "hw": 1}] * 2 and firmware["after_reset"] == {"fw": new, "hw": 1}
    assert firmware["status_after"]["version"] == new
    assert firmware["status_after"]["state"]["upload_state"] == "idle"


def test_update_to_an_image_mcuboot_rejects(firmware_lab, update_image, version, tmp_path):
    """The signed image's last byte is in its signature, which only MCUboot checks: the firmware
    takes the image, and MCUboot rejects it and boots the old version within one poll of the
    reconnect. The update sees that restart by the uptime, and the old version after it."""
    flipped = bytearray(update_image.read_bytes())
    flipped[-1] ^= 0xFF
    (tmp_path / f"flipped-{update_image.name}").write_bytes(flipped)
    new = _version_of(update_image.read_bytes())

    result = firmware_lab.device_update(FIRMWARE, str(tmp_path / f"flipped-{update_image.name}"))
    assert result.ok == (new == version), result.summary
    if result.ok:  # the pinned release updates to itself: only the warning tells
        assert result.warnings[0].startswith(f"the device ran {version} before too"), result.warnings
    else:
        assert _failure(result)[1:] == ("check", f"the device runs {version}, expected {new}")
    phases = (result.data if result.ok else result.error["details"])["phases_s"]
    assert phases["reconnect"] < 30  # not the reconnect's timeout of 120 s
    assert _call(firmware_lab, FIRMWARE, "get_version", via="rest") == {"fw": version, "hw": 1}


class _Update(threading.Thread):
    """``device_update`` in a thread of its own, so the test can cut the power while it runs.
    The target's lease belongs to the Lab's holder, not to one operation, so ``power`` on the
    same Lab runs at once, as a hand on the bench's switch would."""

    def __init__(self, lab: Lab, image: Path) -> None:
        super().__init__(daemon=True, name="update")
        self.lab, self.image = lab, image
        self.uploading = threading.Event()  # the device has taken in part of the image
        self.result: Any = None

    def run(self) -> None:
        self.result = self.lab.device_update(FIRMWARE, str(self.image), progress=self._progress)

    def _progress(self, value: float, total: float | None, message: str | None) -> None:
        # phase index + fraction; in the upload, the fraction is the device's count of bytes in
        if UPLOAD < value < UPLOAD + 1 and "received" in (message or ""):
            self.uploading.set()

    def outcome(self) -> Any:
        self.join(300)  # the timeouts of the upload, the verify and the reconnect, with room
        assert not self.is_alive(), "the update did not end"
        return self.result


@contextmanager
def _updating(lab: Lab, image: Path) -> Iterator[_Update]:
    """An update under way; on the way out it has ended, also when the test failed (so it can't
    reach the next test's device)."""
    update = _Update(lab, image)
    update.start()
    try:
        yield update
    finally:
        update.join(300)


def _boot(lab: Lab) -> tuple[str, str]:
    """MCUboot's swap type on the next boot, and the version that comes up after it."""
    boot = lab.console_expect(FIRMWARE, r"Swap type: (\w+)[\s\S]*?dummy-device ready \(fw (\S+)\)", 60)
    assert boot.ok, boot.summary
    return boot.data["groups"]["1"], boot.data["groups"]["2"]


def test_power_cut_during_the_upload(firmware_lab, update_image, version):
    """The power goes while the image streams into the secondary slot: the update fails in its
    upload, the old version boots with a clean update state, and the next update succeeds.

    Firmware only: the Python simulator has no power control, by design (faults come from
    outside it). The cut is the target's own ``power`` (Renode halts the machine's CPUs; on, it
    boots from its flash with the RAM cleared), once the device reports part of the image received.
    """
    lab = firmware_lab
    assert lab.console_expect(FIRMWARE, r"dummy-device ready", 20).ok
    with _updating(lab, update_image) as update:
        assert update.uploading.wait(120), "the upload never started"
        assert lab.power(FIRMWARE, "off").ok
        off = lab.device_call(FIRMWARE, "get_version", via="rest")
        assert off.error and off.error["code"] == "resource_unavailable", off.summary

        # MCUboot leaves the part of an image alone: no upgrade was requested
        assert lab.power(FIRMWARE, "on").ok
        assert _boot(lab) == ("none", version)
        failed = update.outcome()
    code, phase, reason = _failure(failed)
    assert (code, phase) == ("update_failed", "upload") and reason.startswith(
        ("the connection to", "no answer from the device")), reason

    # the update's state was in RAM: nothing of the cut upload is left
    assert lab.update_status(FIRMWARE).data == {
        "via": "rest", "version": version,
        "state": {
            "logger_active": False, "upload_state": "idle", "upload_received": 0, "upload_total": 0,
            "verify_state": "idle", "verified": False, "apply_ready": False, "error_reason": "none",
        },
    }
    updated = lab.device_update(FIRMWARE, str(update_image))
    assert updated.ok, updated.summary
    assert updated.data["new_version"] == _version_of(update_image.read_bytes())


def test_power_cut_while_mcuboot_copies(firmware_lab, update_image):
    """The power goes while MCUboot copies the new image into the primary slot after ``apply``.
    MCUboot's overwrite-only mode (Zephyr v4.5.1's MCUboot, 2.5.2: ``boot_copy_image``) keeps
    the image and its upgrade request in the secondary slot until the copy is done, so the next
    boot finds the upgrade still pending, erases the primary slot and copies again: the new
    version comes up, and the update, which waits for the device to come back, succeeds.

    Firmware only, as above. The cut follows MCUboot's console line that starts the copy; the
    copy then takes a few seconds in Renode.
    """
    lab = firmware_lab
    new = _version_of(update_image.read_bytes())
    assert lab.console_expect(FIRMWARE, r"dummy-device ready", 20).ok
    with _updating(lab, update_image) as update:
        copying = lab.console_expect(FIRMWARE, r"copying the secondary slot to the primary slot", 180)
        assert copying.ok, copying.summary
        assert lab.power(FIRMWARE, "off").ok
        assert not lab.console_expect(FIRMWARE, r"Jumping to the first image slot", 1.5).ok  # stopped

        assert lab.power(FIRMWARE, "on").ok
        assert _boot(lab) == ("perm", new)  # the copy again, from the start
        updated = update.outcome()
    assert updated.ok, updated.summary
    assert updated.data["new_version"] == new

    # done for good: the next boot copies nothing
    assert lab.reset(FIRMWARE, "hard").ok
    assert _boot(lab) == ("none", new)


def test_firmware_and_shell_module_share_one_renode(firmware_lab, shell_image, version):
    """Two targets, two machines in one Renode. Both lease the bench's Renode, so one target at
    a time; each operation acts on its own target's machine, power included."""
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

    # the shell off: the firmware still runs, and its reset doesn't switch the shell on
    assert lab.power(SHELL, "off").ok
    assert lab.release(SHELL).ok
    assert _call(lab, FIRMWARE, "get_version", via="rest") == {"fw": version, "hw": 1}
    assert lab.reset(FIRMWARE, "hard").ok
    assert lab.console_expect(FIRMWARE, r"dummy-device ready", 10).ok
    assert lab.release(FIRMWARE).ok
    assert lab.console_send(SHELL, "kernel version").ok
    assert not lab.console_expect(SHELL, r"Zephyr version", 1.5).ok
    assert lab.power(SHELL, "on").ok
    _shell(lab, "kernel version", SHELL_VERSION)


def test_debug_the_firmware_through_embedded_debugger_mcp(firmware_lab, firmware_url, version, monkeypatch):
    """Decision 0006 on the firmware: attach halts the core where the ELF knows it, the version
    string is read from memory at the address the ELF tools give, a REST request stops at a
    breakpoint on its handler, and once resumed and detached the firmware answers on REST as
    before."""
    exe = os.environ.get("EMBEDDED_DEBUGGER_MCP") or shutil.which("embedded-debugger-mcp")
    if not exe:
        pytest.skip("no embedded-debugger-mcp (build it, then put it on PATH or set EMBEDDED_DEBUGGER_MCP)")
    monkeypatch.setenv("PATH", f"{Path(exe).resolve().parent}{os.pathsep}{os.environ['PATH']}")
    lab = firmware_lab
    assert _call(lab, FIRMWARE, "get_version", via="rest")["fw"] == version

    attached = lab.debug_attach(FIRMWARE)
    assert attached.ok and attached.data["state"] == "halted", attached
    assert attached.data["pc_location"]["symbol"] and attached.data["pc_location"]["section"] == "text", attached
    registers = lab.debug_registers(FIRMWARE).data["registers"]
    assert registers["pc"] == attached.data["pc"] and 0x20000000 <= int(registers["sp"], 16) < 0x20030000
    refused = lab.reset(FIRMWARE)
    assert refused.error["code"] == "target_busy" and refused.error["details"]["hint"] == "debug_detach first"

    marker = lab.elf_size_report(FIRMWARE, filter="^version_marker$").data["symbols"]
    assert [m["name"] for m in marker] == ["version_marker"]
    memory = lab.debug_read_memory(FIRMWARE, marker[0]["address"], marker[0]["size"])
    assert memory.ok and memory.data["text"] == f"DUMMYFW_VERSION={version}.", memory
    assert memory.data["location"]["symbol"] == "version_marker"

    status = lab.debug_call(FIRMWARE, "get_status")
    assert status.ok and status.data["parsed"]["state"] == "halted", status
    assert status.data["parsed"]["pc"] == int(attached.data["pc"], 16)
    fault = lab.debug_fault(FIRMWARE)
    assert fault.ok and fault.data["evidence"]["in_exception"] is False, fault  # a healthy core

    # a breakpoint on the REST handler (iap.c has a static one of the same name); the request
    # waits while the core is halted there, and gets its answer once it runs on
    at = lab.debug_breakpoint(FIRMWARE, "rest.c:handler")
    assert at.ok and at.data["location"]["symbol"] == "handler", at
    answer: dict[str, Any] = {}
    request = threading.Thread(target=lambda: answer.update(reply=_http(firmware_url, "GET", "/api/version")))
    assert lab.debug_resume(FIRMWARE).ok
    request.start()
    hit = lab.debug_wait(FIRMWARE, timeout_s=10)
    assert hit.ok and hit.data["pc"] == at.data["address"], hit
    assert hit.data["pc_location"]["file"].endswith("rest.c"), hit
    stepped = lab.debug_step(FIRMWARE)
    assert stepped.ok and stepped.data["pc_location"]["symbol"] == "handler", stepped
    assert int(stepped.data["pc"], 16) > int(at.data["address"], 16)
    assert request.is_alive() and not answer  # no answer from a halted core
    assert lab.debug_breakpoint(FIRMWARE, action="clear").data["breakpoints"] == []
    assert lab.debug_resume(FIRMWARE).ok
    request.join(10)
    status, body = answer["reply"]
    assert status == 200 and json.loads(body)["firmware"] == version, answer
    assert _call(lab, FIRMWARE, "get_version", via="rest")["fw"] == version
    detached = lab.debug_detach(FIRMWARE)
    assert detached.ok, detached
    assert _call(lab, FIRMWARE, "get_version", via="rest")["fw"] == version
