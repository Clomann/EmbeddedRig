"""MCUmgr's SMP protocol on a serial line, against a model of a Zephyr board with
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
        self.lose_every = 0  # every so many answers one gets lost
        self.params = True
        self.starts = True  # False: new firmware crashes, and the watchdog resets the board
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
        if self.lose_every and len(self.commands) % self.lose_every == 0:
            return
        body = cbor2.dumps(answer)
        out = struct.pack(">BBHHBB", 1 << 3 | op + 1, 0, len(body), group, sequence, command) + body
        out = (len(out) + 2).to_bytes(2) + out + binascii.crc_hqx(out, 0).to_bytes(2)
        coded = binascii.b2a_base64(out, newline=False)
        for at in range(0, len(coded), 124):
            os.write(self.master, (b"\x04\x14" if at else b"uart:~$ \x06\x09") + coded[at : at + 124] + b"\n")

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
                if len(self.upload["data"]) == self.upload["len"]:
                    assert hashlib.sha256(self.upload["data"]).digest() == self.upload["sha"]
                    self.slots[1] = Slot(self.upload["data"])
                return {"off": len(self.upload["data"])}
        return {"rc": 8}  # not supported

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
def make_lab(board, tmp_path):
    labs = []

    def make() -> Lab:
        root = tmp_path / f"profiles-{len(labs)}"
        docs = {
            "targets": {"target": TARGET, "board": "dummy-board", "bench": "zephyr", "api": "smp",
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


def test_smp_commands_as_device_operations(board, make_lab):
    lab = make_lab()
    assert lab.device_call(TARGET, "echo", {"text": "hello " * 60}).data["result"] == "hello " * 60  # several lines
    refused = lab.device_call(TARGET, "tasks")
    assert refused.error["code"] == "device_error" and "ENOTSUP" in refused.summary
    board.lose_every = 1
    assert lab.device_call(TARGET, "echo", {"text": "x"}).error["code"] == "timeout"
    assert board.commands.count((2, 0, 0)) == 2  # a write isn't repeated: it may have been carried out
