"""Updates through MCUmgr's SMP protocol on a serial line, against a model of a Zephyr board with
MCUboot. The model has its own framing, so that it checks ours."""

from __future__ import annotations

import binascii
import hashlib
import os
import select
import struct
import threading
import time
import tty
from pathlib import Path

import cbor2
import pytest
import yaml
from helpers import REPO_PROFILES

from embeddedrig.core.lab import Lab

TARGET = "zephyr-board"
BUFFER = 384  # CONFIG_MCUMGR_TRANSPORT_NETBUF_SIZE
LINE = 128  # CONFIG_UART_MCUMGR_RX_BUF_SIZE


def mcuboot_image(version: str, size: int = 6000, build: int = 0, key: bytes = b"ours") -> bytes:
    """An image as imgtool signs it: header, code, a protected TLV, the hash and a "signature"."""
    protected = struct.pack("<HHHH", 0x6908, 12, 0x50, 4) + b"\1\0\0\0"
    code = hashlib.shake_128(version.encode()).digest(size)
    numbers = [int(n) for n in version.split(".")]
    head = struct.pack("<IIHHIIBBHI4x", 0x96F3B83D, 0, 32, len(protected), size, 0, *numbers, build)
    signed = head + code + protected
    tlvs = struct.pack("<HH", 0x10, 32) + hashlib.sha256(signed).digest() + struct.pack("<HH", 0x24, len(key)) + key
    return signed + struct.pack("<HH", 0x6907, 4 + len(tlvs)) + tlvs


class Slot(dict):
    """What the image list says about a slot; as Zephyr does by default, only flags that are set."""

    def __init__(self, data: bytes, **flags: bool) -> None:
        major, minor, revision, build = struct.unpack_from("<BBHI", data, 20)
        end = 32 + struct.unpack_from("<I", data, 12)[0] + struct.unpack_from("<H", data, 10)[0]
        super().__init__(version=f"{major}.{minor}.{revision}" + (f".{build}" if build else ""),
                         hash=data[end + 8 : end + 40], **flags)
        self.data = data


class Board:
    """SMP server and MCUboot. Between the frames it logs."""

    def __init__(self, image: bytes) -> None:
        self.slots: list[Slot | None] = [Slot(image, active=True, confirmed=True), None]
        self.master, slave = os.openpty()
        tty.setraw(slave)
        self.slave, self.path = slave, os.ttyname(slave)
        self.down_until = 0.0
        self.upload = {"len": 0, "sha": b"", "data": b""}
        self.late_every = 0  # every so many answers one comes only with the next
        self.late = b""
        self.params = True
        self.starts = True  # False: new firmware crashes, and the watchdog resets the board
        self.fails_after: float | None = None  # seconds new firmware runs until ``failure``
        self.failure = self.boot  # it crashes, and the watchdog resets the board
        self.crashes_at: int | None = None  # so far an upload gets before the board restarts, each time
        self.commands: list[tuple[int, int, int]] = []  # operation, group, command
        self.sizes: list[int] = []
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def close(self) -> None:
        self._stop.set()
        self._thread.join()
        os.close(self.master)
        os.close(self.slave)

    def _serve(self) -> None:
        text, frame = b"", b""
        while not self._stop.is_set():
            if not select.select([self.master], [], [], 0.02)[0]:
                continue
            text += os.read(self.master, 4096)
            if time.monotonic() < self.down_until:
                text = b""
            *lines, text = text.split(b"\n")
            for line in lines:
                assert len(line) < LINE and line[:2] in (b"\x06\x09", b"\x04\x14"), line
                frame = (frame if line[0] == 4 else b"") + binascii.a2b_base64(line[2:])
                size = int.from_bytes(frame[:2]) + 2
                if len(frame) >= size:
                    assert len(frame) == size <= BUFFER and binascii.crc_hqx(frame[2:], 0) == 0
                    self._request(frame[2:-2])

    def _request(self, packet: bytes) -> None:
        op, _, length, group, sequence, command = struct.unpack(">BBHHBB", packet[:8])
        version, op = op >> 3, op & 7
        assert version == 1 and length == len(packet) - 8
        self.commands.append((op, group, command))
        self.sizes.append(len(packet))
        answer = self._answer((op, group, command), cbor2.loads(packet[8:]))
        os.write(self.master, b"[00:00:01.000,000] <inf> app: tick\r\n")
        body = cbor2.dumps(answer)
        out = struct.pack(">BBHHBB", 1 << 3 | op + 1, 0, len(body), group, sequence, command) + body
        out = (len(out) + 2).to_bytes(2) + out + binascii.crc_hqx(out, 0).to_bytes(2)
        coded = binascii.b2a_base64(out, newline=False)
        lines = b"".join((b"\x04\x14" if at else b"uart:~$ \x06\x09") + coded[at : at + 124] + b"\n"
                         for at in range(0, len(coded), 124))
        os.write(self.master, self.late)
        self.late = b""
        if self.late_every and len(self.commands) % self.late_every == 0:
            self.late = lines
        else:
            os.write(self.master, lines)

    def _answer(self, what: tuple[int, int, int], data: dict) -> dict:
        match what:
            case (2, 0, 0):
                return {"r": data["d"]}
            case (0, 0, 6) if self.params:
                return {"buf_size": BUFFER, "buf_count": 4}
            case (2, 0, 5):
                threading.Timer(0.1, self.boot).start()
                return {}
            case (0, 1, 0):
                return {"images": [{"slot": i, **slot} for i, slot in enumerate(self.slots) if slot]}
            case (2, 1, 0):
                if "hash" in data:
                    slot = next((s for s in self.slots if s and s["hash"] == data["hash"]), None)
                    if slot is None:
                        return {"err": {"group": 1, "rc": 8}}
                    slot["pending"] = True
                elif data["confirm"]:
                    self.slots[0]["confirmed"] = True
                return self._answer((0, 1, 0), {})
            case (2, 1, 1):
                if data["off"] == 0:
                    if self.slots[1] and self.slots[1].get("pending"):
                        return {"err": {"group": 1, "rc": 28}}
                    if data["sha"] != self.upload["sha"]:  # else it goes on where it was
                        assert len(data["data"]) >= 32  # the image's header
                        self.upload = {"len": data["len"], "sha": data["sha"], "data": b""}
                if data["off"] == len(self.upload["data"]):
                    self.upload["data"] += data["data"]
                if self.crashes_at and len(self.upload["data"]) >= self.crashes_at:
                    self.upload = {"len": 0, "sha": b"", "data": b""}
                    return {"off": 0}
                if len(self.upload["data"]) == self.upload["len"]:
                    assert hashlib.sha256(self.upload["data"]).digest() == self.upload["sha"]
                    self.slots[1] = Slot(self.upload["data"])
                return {"off": len(self.upload["data"])}
        return {"rc": 8}  # not supported

    def hang(self) -> None:
        self.down_until = float("inf")

    def boot(self) -> None:
        """MCUboot: swap to an image on trial, back from one that wasn't confirmed."""
        self.down_until = time.monotonic() + 0.3
        old, new = self.slots
        self.upload = {"len": 0, "sha": b"", "data": b""}
        if new and new.pop("pending", False):
            if not new.data.endswith(b"ours"):
                self.slots[1] = None  # the signature doesn't fit: erased
                return
            old.pop("active")
            self.slots = [new, old]
            new["active"] = True
            if not self.starts:
                self.boot()
            elif self.fails_after is not None:
                threading.Timer(self.fails_after, self.failure).start()
        elif not old.get("confirmed"):
            old.pop("active")
            self.slots = [new, old]
            new["active"] = True


@pytest.fixture
def board():
    board = Board(mcuboot_image("1.0.0"))
    yield board
    board.close()


@pytest.fixture
def make_lab(board, tmp_path, request):
    labs = []
    console = {"console": {"driver": "serial-console", "resource": "uart"}} if getattr(request, "param", False) else {}

    def make(**update) -> Lab:
        root = tmp_path / f"profiles-{len(labs)}"
        docs = {
            "targets": {"target": TARGET, "board": "dummy-board", "bench": "zephyr", "api": "smp",
                        "capabilities": {"update": {"driver": "mcumgr", "interface": "smp", "restart_timeout": 10, **update},
                                         **console},
                        "interfaces": {"smp": {"transport": "serial", "resource": "uart", "protocol": "smp",
                                               "timeout": 0.5}}},
            "benches": {"bench": "zephyr", "resources": {"uart": {"type": "serial_port", "path": board.path}}},
            "boards": yaml.safe_load((REPO_PROFILES / "boards" / "dummy-board.yaml").read_text()),
            "apis": {"api": "smp", "operations": {
                "echo": {"kind": "command", "args": {"text": {"type": "string"}}, "result": {"type": "string"},
                         "bindings": {"smp": {"group": 0, "id": 0, "op": "write", "data": {"d": "{text}"}, "result": "$.r"}}},
                "tasks": {"kind": "read", "bindings": {"smp": {"group": 0, "id": 2, "op": "read"}}},
            }},
        }
        for folder, doc in docs.items():
            (root / folder).mkdir(parents=True)
            (root / folder / "zephyr.yaml").write_text(yaml.safe_dump(doc))
        labs.append(Lab(root, env={}, state_dir=tmp_path / "state", holder=f"test-{len(labs)}"))
        return labs[-1]

    yield make
    for lab in labs:
        lab.close()


# A/B: a port of its own, and one it shares with the console (decision 0014)
both_ports = pytest.mark.parametrize("make_lab", [False, True], indirect=True, ids=["own port", "console's port"])


def _write(tmp_path, *args, **kwargs) -> str:
    path = tmp_path / "zephyr.signed.bin"
    path.write_bytes(mcuboot_image(*args, **kwargs))
    return str(path)


@both_ports
def test_smp_commands_as_device_operations(board, make_lab):
    lab = make_lab()
    assert lab.device_call(TARGET, "echo", {"text": "hello " * 60}).data["result"] == "hello " * 60  # several lines
    refused = lab.device_call(TARGET, "tasks")
    assert refused.error["code"] == "device_error" and "ENOTSUP" in refused.summary
    board.late_every = 1
    for text in ("x", "y"):  # the answer to x comes while y waits for its own
        assert (lab.device_call(TARGET, "echo", {"text": text}).error or {}).get("code") == "timeout"
    assert board.commands.count((2, 0, 0)) == 3  # a write isn't repeated: it may have been carried out


@both_ports
def test_update_over_a_lossy_line(board, make_lab, tmp_path):
    """An update with late answers, to another version and then to other code of the same one."""
    lab = make_lab(erase_timeout=1)
    reports = []
    image = _write(tmp_path, "1.2.0", build=7)
    board.late_every = 5
    data = Path(image).read_bytes()  # an earlier try broke off after 2000 bytes
    board.upload = {"len": len(data), "sha": hashlib.sha256(data).digest(), "data": data[:2000]}
    done = lab.device_update(TARGET, image, progress=lambda value, total, message: reports.append((value, message)))
    assert done.ok, done.summary
    assert (done.data["old_version"], done.data["new_version"]) == ("1.0.0", "1.2.0.7") and not done.warnings
    assert board.slots[0]["confirmed"] and board.slots[0].data == data
    assert max(board.sizes) > BUFFER * 0.9  # it uses the buffer the device has
    uploads = [message for _, message in reports if "KiB received" in message]
    assert len(uploads) > 5 and uploads[-1].endswith("upload 5/5 KiB received"), uploads
    assert lab.update_status(TARGET).data["version"] == "1.2.0.7"

    # same version, other code: told apart by the hash
    again = lab.device_update(TARGET, _write(tmp_path, "1.2.0", size=5000, build=7), version="1.2.0+7")
    assert again.ok and not again.warnings and len(board.slots[0].data) < 5300, again

    board.commands.clear()
    same = lab.device_update(TARGET, str(tmp_path / "zephyr.signed.bin"))
    assert same.ok and "runs this image already" in same.warnings[0], same
    assert (2, 1, 1) not in board.commands


def test_updates_that_do_not_take(board, make_lab, tmp_path):
    """MCUboot refuses the image, the new firmware crashes, or it is left on trial: the report says
    which image runs."""
    lab = make_lab()
    not_signed = tmp_path / "zephyr.bin"
    not_signed.write_bytes(bytes(1000))
    wrong = lab.device_update(TARGET, str(not_signed))
    assert wrong.error["code"] == "invalid_argument" and "zephyr.signed.bin" in wrong.summary
    assert board.commands == []

    for key, starts in ((b"else", True), (b"ours", False)):
        board.starts = starts
        failed = lab.device_update(TARGET, _write(tmp_path, "2.0.0", key=key))
        assert failed.error["details"]["failed_phase"] == "reconnect", failed.summary
        assert "back with the old image (1.0.0)" in failed.summary
        assert failed.error["details"]["device_state"][0]["version"] == "1.0.0"

    board.starts, board.params = True, False  # a device that doesn't tell its buffer size
    lab.close()
    lab = make_lab(confirm=False)
    trial = lab.device_update(TARGET, _write(tmp_path, "2.0.0"))
    assert trial.ok and "on trial" in trial.warnings[0], trial
    board.boot()
    time.sleep(0.4)
    assert lab.update_status(TARGET).data["version"] == "1.0.0"

    board.slots[1]["pending"] = True
    pending = lab.device_update(TARGET, _write(tmp_path, "3.0.0"))
    assert pending.error["details"]["failed_phase"] == "upload" and "IMAGE_ALREADY_PENDING" in pending.summary, pending


def test_firmware_that_fails_after_its_first_answer(board, make_lab, tmp_path):
    """A/B: confirmed at once it stays, although it crashes; with ``confirm_after`` the old one comes back."""
    board.fails_after = 1.5
    at_once = make_lab()
    kept = at_once.device_update(TARGET, _write(tmp_path, "2.0.0"))
    assert kept.ok, kept.summary
    time.sleep(2)
    assert at_once.update_status(TARGET).data["version"] == "2.0.0"
    at_once.close()

    watched = make_lab(confirm_after=3, restart_timeout=3)
    undone = watched.device_update(TARGET, _write(tmp_path, "3.0.0"))
    details = undone.error["details"]
    assert details["failed_phase"] == "check" and "went back to the old one (2.0.0)" in undone.summary, undone
    assert details["device_state"][0]["version"] == "2.0.0"

    board.fails_after = None
    started = time.monotonic()
    good = watched.device_update(TARGET, _write(tmp_path, "4.0.0"))
    assert good.ok and time.monotonic() - started > 3, good
    assert board.slots[0]["confirmed"] and board.slots[0]["version"] == "4.0.0"

    board.fails_after, board.failure = 1.5, board.hang  # no watchdog
    silent = watched.device_update(TARGET, _write(tmp_path, "5.0.0"))
    assert silent.error["details"]["failed_phase"] == "check" and "stopped answering" in silent.summary, silent
    assert not board.slots[0].get("confirmed")


def test_upload_to_a_device_that_keeps_restarting(board, make_lab, tmp_path):
    """It loses the upload each time, always after some progress: that has to end too."""
    board.crashes_at = 2000
    failed = make_lab().device_update(TARGET, _write(tmp_path, "2.0.0"))
    assert failed.error["details"]["failed_phase"] == "upload" and "keep restarting" in failed.summary, failed
    assert board.commands.count((2, 1, 1)) < 50
