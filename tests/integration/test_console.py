"""The dummy target's console through the factory-selected serial console backend."""

from __future__ import annotations

import os
import pty
import select
import threading
import time
import tty

import pytest

from embeddedrig.bench.backends import buffered_console
from embeddedrig.core.errors import ExpectMismatch, InvalidArgument, ResourceUnavailable


@pytest.fixture(params=["serial_console", "labgrid"])
def console(lab, request):
    """A/B: the same scenario on our own backend and on labgrid's serial driver (decision 0008)."""
    target = lab.targets.get("dummy-device")
    spec = target.profile.capabilities["console"]
    _, resource = target.resource(spec.resource)
    con = lab.factory.create(
        "backends",
        kind="console",
        driver=request.param,
        config={**spec.params, "resource": resource.model_dump()},
        resource_type=resource.type,
    )
    yield con.capability("console")
    con.close()


def test_boot_log_shell_and_cursors(console, sim):
    start = console.cursor
    sim.device.reset("hard")
    m = console.expect(r"ready \(fw (?P<fw>\S+)\)", timeout=3, since=start)
    assert m.groups["fw"] == "0.9.0"

    console.send("version\r")
    assert console.expect(r"fw=(\S+) hw=(\d)", timeout=2).groups == {"1": "0.9.0", "2": "1"}

    chunk = console.read(since=start)
    assert "[boot] dummy bootloader" in chunk.text and chunk.end == console.cursor
    assert console.read(since=chunk.end).text == ""

    # the previous match is consumed: the same boot banner is not found again
    with pytest.raises(ExpectMismatch) as exc:
        console.expect(r"dummy-device ready", timeout=0.3)
    assert exc.value.details["tail"].endswith("> ")  # output after the previous match
    with pytest.raises(InvalidArgument):
        console.expect("(", timeout=0.1)


class ChattyDevice:
    """A pty that keeps what it receives and, from ``flood`` on, sends as fast as it is read."""

    def __init__(self) -> None:
        self.master, self._slave = pty.openpty()
        tty.setraw(self._slave)
        os.set_blocking(self.master, False)
        self.path = os.ttyname(self._slave)
        self.received = b""
        self._data, self._stop = b"", threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def flood(self, data: bytes) -> None:
        self._data = data

    def _run(self) -> None:
        while not self._stop.is_set():
            readable, writable, _ = select.select([self.master], [self.master] if self._data else [], [], 0.05)
            if readable:
                self.received += os.read(self.master, 4096)
            if writable:
                self._data = self._data[os.write(self.master, self._data[:512]):]

    def close(self) -> None:
        self._stop.set()
        self._thread.join(2)
        os.close(self.master)
        os.close(self._slave)


@pytest.mark.parametrize("driver", ["serial_console", "labgrid"])
def test_a_port_that_disappears_and_comes_back(driver, lab, tmp_path, monkeypatch):
    """A chip's own USB port goes away with each reset: the console keeps its output and takes the port
    up again, and what is sent meanwhile waits for it. Away for too long is an error, but not for good."""
    port = tmp_path / "ttyACM-chip"

    def plug_in() -> ChattyDevice:
        device = ChattyDevice()
        port.symlink_to(device.path)
        return device

    def unplug(device: ChattyDevice) -> None:
        port.unlink()
        device.close()

    device = plug_in()
    console = lab.factory.create("backends", kind="console", driver=driver, resource_type="serial_port",
                                 config={"resource": {"type": "serial_port", "path": str(port)}}).capability("console")
    try:
        device.flood(b"first boot\n")
        console.expect("first boot\n", timeout=5)
        unplug(device)
        time.sleep(0.2)
        with pytest.raises(ResourceUnavailable):  # it says that the port is gone, not that nothing came
            console.expect("second boot", timeout=0.1)
        sending = threading.Thread(target=console.send, args=("hello",))
        sending.start()
        time.sleep(0.3)
        device = plug_in()
        sending.join(5)
        device.flood(b"second boot\n")
        console.expect("second boot\n", timeout=5)
        assert device.received == b"hello" and console.read(since=0).text == "first boot\nsecond boot\n"

        monkeypatch.setattr(buffered_console, "BACK_WITHIN_S", 0.2)
        unplug(device)
        time.sleep(0.2)
        for use in (lambda: console.send("lost"), lambda: console.expect("third boot", timeout=30)):
            with pytest.raises(ResourceUnavailable, match="not back within 0.2 s"):
                use()
        device = plug_in()
        time.sleep(0.5)
        console.send("again")
        device.flood(b"third boot\n")
        console.expect("third boot\n", timeout=5)
        assert device.received == b"again"
    finally:
        console.close()
        device.close()


@pytest.mark.parametrize("driver", ["serial_console", "labgrid"])
def test_busy_consoles_lose_nothing(driver, lab):
    """Three consoles at once, each flooded while it is written to: every byte arrives, in order.
    labgrid keeps one call stack per process, so its driver calls must not overlap."""
    flood = "".join(f"line {i:05d} of the flood\n" for i in range(4000))
    devices = [ChattyDevice() for _ in range(3)]
    consoles = []
    try:
        for device in devices:
            backend = lab.factory.create("backends", kind="console", driver=driver, resource_type="serial_port",
                                         config={"resource": {"type": "serial_port", "path": device.path}})
            consoles.append(backend.capability("console"))
        for device in devices:
            device.flood(flood.encode())  # after opening, which drops what came before
        for i in range(200):
            for console in consoles:
                console.send(f"{i % 10}")
        for console in consoles:
            console.expect("line 03999 of the flood\n", timeout=15)
            assert console.read().text == flood
        deadline = time.monotonic() + 2
        while any(len(d.received) < 200 for d in devices) and time.monotonic() < deadline:
            time.sleep(0.01)
        assert [d.received for d in devices] == 3 * [b"0123456789" * 20]
    finally:
        for closing in (*consoles, *devices):
            closing.close()
