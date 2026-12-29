"""The CAN bus of a target, on python-can's virtual bus: a small ECU of the test's own answers on
the other end, as a device under test would."""

from __future__ import annotations

import errno
import shutil
import threading
import time
import uuid

import can
import pytest
import yaml
from can.interfaces.virtual import VirtualBus
from helpers import REPO_PROFILES

from embeddedrig.bench.capabilities.can import FrameFilter, parse_frame
from embeddedrig.core.errors import InvalidArgument
from embeddedrig.frontends.cli.main import main

TARGET = "dummy-device"


class Ecu:
    """Answers a request on 7DF with two frames on 7E8, and counts what it receives."""

    def __init__(self, channel: str) -> None:
        self.bus = can.Bus(interface="virtual", channel=channel)
        self.received: list[can.Message] = []
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self) -> None:
        while not self._stop.is_set():
            message = self.bus.recv(0.02)
            if message is None:
                continue
            self.received.append(message)
            if message.arbitration_id == 0x7DF:
                self.send(0x7E8, b"\x10\x14\x49\x02")
                self.send(0x7E8, b"\x21\x31\x44\x34")

    def send(self, identifier: int, data: bytes) -> None:
        self.bus.send(can.Message(arbitration_id=identifier, data=data, is_extended_id=identifier > 0x7FF))

    def close(self) -> None:
        self._stop.set()
        self._thread.join(2)
        self.bus.shutdown()


@pytest.fixture
def channel() -> str:
    return f"test-{uuid.uuid4()}"


@pytest.fixture
def ecu(channel):
    ecu = Ecu(channel)
    yield ecu
    ecu.close()


@pytest.fixture
def profiles(tmp_path, channel):
    root = tmp_path / "profiles"
    shutil.copytree(REPO_PROFILES, root)
    path = root / "benches" / "dummy.yaml"
    bench = yaml.safe_load(path.read_text())
    bench["resources"]["can0"] = {"type": "can_interface", "backend": "python-can", "interface": "virtual",
                                  "channel": channel, "buffer": 5000}
    bench["resources"]["can-typo"] = {"type": "can_interface", "backend": "python-can", "interface": "sockercan"}
    path.write_text(yaml.safe_dump(bench))
    path = root / "targets" / f"{TARGET}.yaml"
    target = yaml.safe_load(path.read_text())
    target["capabilities"]["can"] = {"resource": "can0"}
    path.write_text(yaml.safe_dump(target))
    return root


def test_request_and_response(mcp, ecu):
    resources = mcp("bench_status", bench="dummy")["data"]["benches"]["dummy"]
    assert resources["can0"]["status"] == "ok"
    assert resources["can-typo"]["status"] == "unavailable" and "socketcan" in resources["can-typo"]["detail"]
    assert "resource:dummy/can0" in mcp("target_acquire", target=TARGET)["data"]["keys"]

    sent = mcp("can_send", target=TARGET, frames=["7DF#020902"])
    assert sent["ok"] and sent["data"]["sent"] == 1, sent
    first = mcp("can_expect", target=TARGET, frame="7E8#10??4902*", timeout_s=2)
    assert first["ok"] and first["data"]["frame"] == "7E8#10144902", first
    second = mcp("can_expect", target=TARGET, frame="7E8", timeout_s=2)  # the match before is consumed
    assert second["data"]["frame"] == "7E8#21314434"

    missing = mcp("can_expect", target=TARGET, frame="7E8#30*", timeout_s=0.2, since=0)
    assert missing["error"]["code"] == "expect_mismatch"
    assert missing["error"]["details"]["tail"] == ["7E8#10144902", "7E8#21314434"]

    # unsolicited frames wait for the next read; ``match`` filters, ``counts`` has them all
    ecu.send(0x18FF50E5, b"\x01")
    ecu.send(0x123, b"")
    mcp("can_expect", target=TARGET, frame="123#", timeout_s=2)
    assert mcp("can_read", target=TARGET, match=["18FF"])["error"]["code"] == "invalid_argument"
    read = mcp("can_read", target=TARGET, match=["18FF??E5", "123"])
    assert [f["frame"] for f in read["data"]["frames"]] == ["18FF50E5#01", "123#"]
    assert read["data"]["counts"] == {"123": 1, "18FF50E5": 1} and read["data"]["dropped"] == 0
    assert mcp("can_read", target=TARGET)["data"]["frames"] == []
    assert mcp("can_read", target=TARGET, since=0, max_frames=1)["data"]["truncated"] == 3


def test_a_reset_starts_the_search_anew(lab, ecu):
    """Like the console: what came before a reset doesn't count as the answer to it."""
    lab.can_read(TARGET)
    ecu.send(0x700, b"\x00")
    assert lab.can_expect(TARGET, "700", timeout_s=2, since=0).ok
    assert lab.ensure_state(TARGET, "app").ok and lab.reset(TARGET).ok
    assert not lab.can_expect(TARGET, "700", timeout_s=0.2).ok
    ecu.send(0x700, b"\x05")
    assert lab.can_expect(TARGET, "700", timeout_s=2).data["frame"] == "700#05"


def test_command_line(env, state_dir, profiles, ecu, monkeypatch, capsys):
    for key, value in {**env, "EMBEDDEDRIG_STATE_DIR": str(state_dir)}.items():
        monkeypatch.setenv(key, value)

    def cli(*args: str) -> tuple[int, str]:
        code = main(["--profiles", str(profiles), "can", TARGET, *args])
        return code, capsys.readouterr().out

    code, out = cli("send", "7DF#020902", "--expect", "7E8#21*")
    assert code == 0 and "received 7E8#21314434" in out
    open_bus = VirtualBus.__init__

    def open_and_hear_a_beat(bus, *args, **kwargs):  # only once it listens, however long that took
        open_bus(bus, *args, **kwargs)
        threading.Timer(0.1, ecu.send, (0x700, b"\x05")).start()

    monkeypatch.setattr(VirtualBus, "__init__", open_and_hear_a_beat)
    code, out = cli("read", "--duration", "0.8", "--match", "7??")
    assert code == 0 and out.endswith(" 700#05\n") and out.count("\n") == 1
    assert cli("expect", "123", "--timeout", "0.1")[0] == 1


def test_paced_and_fast_sending(lab, ecu, monkeypatch):
    """Paced frames keep their rate without drifting; without an interval every frame arrives, also
    when the controller's queue is full now and then, as SocketCAN reports by an error."""
    paced = lab.can_send(TARGET, ["100#01", "101#02"], count=25, interval_ms=4)
    assert paced.ok and 0.19 < paced.data["duration_s"] < 0.5, paced
    calls = []
    send = VirtualBus.send

    def sometimes_full(bus, msg, timeout=None):
        calls.append(msg)
        if len(calls) % 100 == 0:
            raise can.CanOperationError("No buffer space available", errno.ENOBUFS)
        send(bus, msg, timeout)

    monkeypatch.setattr(VirtualBus, "send", sometimes_full)
    fast = lab.can_send(TARGET, [f"200#{i:04X}" for i in range(1000)], count=2)
    assert fast.ok, fast
    monkeypatch.undo()
    deadline = time.monotonic() + 5
    while len(ecu.received) < 2050 and time.monotonic() < deadline:
        time.sleep(0.01)
    data = [bytes(m.data) for m in ecu.received[50:]]
    assert data == [i.to_bytes(2) for i in range(1000)] * 2


def test_a_flood_is_read_without_gaps_and_an_overflow_is_reported(lab, ecu):
    lab.can_read(TARGET)
    for i in range(3000):
        ecu.send(0x300, i.to_bytes(2))
    lab.can_expect(TARGET, "300#0BB7", timeout_s=5)
    read = lab.can_read(TARGET, max_frames=3000)
    assert [f["frame"] for f in read.data["frames"]] == [f"300#{i:04X}" for i in range(3000)]
    for i in range(6000):  # the profile's buffer holds 5000
        ecu.send(0x301, i.to_bytes(2))
    lab.can_expect(TARGET, "301#176F", timeout_s=5)
    read = lab.can_read(TARGET)
    assert read.data["dropped"] == 1000 and "lost" in read.warnings[0]
    assert read.data["counts"] == {"301": 5000}


@pytest.mark.parametrize("text", ["123#DEADBEEF", "18DB33F1#0201", "123#", "123#R", "123##1" + "AB" * 64, "123##0AA"])
def test_frames_as_text(text):
    assert str(parse_frame(text)) == text and FrameFilter(text.split("#")[0]).matches(parse_frame(text))


@pytest.mark.parametrize("text", ["123", "12#00", "800#00", "123#123", "123#" + "00" * 9, "123##0" + "00" * 9, "123##1R"])
def test_invalid_frames(text):
    with pytest.raises(InvalidArgument):
        parse_frame(text)
