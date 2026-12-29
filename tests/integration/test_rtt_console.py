"""The RTT console over a running OpenOCD: the console scenario on a target without a UART. The
target is the dummy device with its console in a RAM buffer; OpenOCD's side follows its source
(0.12: ``src/rtt/rtt.c``, ``src/target/rtt.c``), with the behaviour the backend works around."""

from __future__ import annotations

import shutil
import socketserver
import struct
import threading
import time

import pytest
import yaml
from helpers import REPO_PROFILES

from embeddedrig.bench.backends.base import Backend
from embeddedrig.bench.backends.openocd import rtt
from embeddedrig.bench.capabilities.power import PowerSwitch
from embeddedrig.simulators.dummy_device.console import ConsoleShell
from embeddedrig.simulators.dummy_device.fake_tools import ToolError
from embeddedrig.simulators.dummy_device.openocd_server import OpenOcdServer

RAM, RAM_SIZE = 0x20000000, 0x4000
IDENT = b"SEGGER RTT\0\0\0\0\0\0"
UP_SIZE, DOWN_SIZE = 1024, 16  # SEGGER's defaults


class RttFirmware(ConsoleShell):
    """The dummy's console on RTT channel 0: a control block and two ring buffers in RAM."""

    class _NoPort:
        def write(self, data: bytes) -> None: ...

    def __init__(self) -> None:
        super().__init__(self._NoPort())
        self.ram = bytearray(RAM_SIZE)
        self.at = RAM + 0x1230  # where this image's linker put the block
        self.powered = True
        self.input_every, self.reads_input_at = 0.1, 0.0  # a shell thread that is seldom scheduled
        self.lock = threading.RLock()

    def word(self, address: int, value: int | None = None) -> int:
        at = address - RAM
        if value is not None:
            self.ram[at : at + 4] = struct.pack("<I", value)
        return struct.unpack_from("<I", self.ram, at)[0]

    def init(self) -> None:
        """The start-up code clears the RAM, then SEGGER_RTT_Init fills the block, its name last."""
        with self.lock:
            self.ram[:] = bytes(RAM_SIZE)
            buffers = self.at + 0x100
            for i, value in enumerate([1, 1, buffers - 16, buffers, UP_SIZE, 0, 0, 0,
                                       buffers - 16, buffers + UP_SIZE, DOWN_SIZE, 0, 0, 0]):
                self.word(self.at + 16 + 4 * i, value)
            self.ram[self.at - RAM + 0xF0 : self.at - RAM + 0xF9] = b"Terminal\0"
            self.ram[self.at - RAM : self.at - RAM + 16] = IDENT

    def write(self, text: str) -> None:
        with self.lock:
            if "bootloader" in text:
                self.init()
            up = self.at + 24
            for byte in text.encode():
                w = self.word(up + 12)
                if (w + 1) % UP_SIZE == self.word(up + 16):
                    return  # full: SEGGER's default mode skips
                self.ram[self.word(up + 4) - RAM + w] = byte
                self.word(up + 12, (w + 1) % UP_SIZE)

    def take_input(self) -> None:
        with self.lock:
            down, data = self.at + 48, b""
            while (r := self.word(down + 16)) != self.word(down + 12):
                data += self.ram[self.word(down + 4) - RAM + r : self.word(down + 4) - RAM + r + 1]
                self.word(down + 16, (r + 1) % DOWN_SIZE)
        self._on_input(data)


class RttOpenOcd(OpenOcdServer):
    """OpenOCD's ``rtt`` commands and server, and ``read_memory``."""

    def __init__(self, probe, firmware: RttFirmware) -> None:
        super().__init__(probe)
        self.fw = firmware
        self.setup: tuple[int, int, bytes] | None = None
        self.block: int | None = None
        self.changed = self.started = self.polling = False
        self.channels = 0  # read from the block at the start only
        self.servers: dict[int, socketserver.ThreadingTCPServer] = {}
        self.clients: list = []
        self.searches = 0
        self.poll_s, self.polled_at = 0.1, 0.0
        self.done = threading.Event()
        threading.Thread(target=self._timer, daemon=True).start()

    def close(self) -> None:
        self.done.set()
        for port in list(self.servers):
            self._serve(port, None)
        super().close()

    def _command(self, words: list[str]) -> str:
        if words[0] == "read_memory":
            address, bits, count = (int(w, 0) for w in words[1:4])
            data = self._memory(address, count * bits // 8)
            return " ".join(hex(v) for v in struct.unpack(f"<{count}{ {8: 'B', 32: 'I'}[bits] }", data))
        if words[0] != "rtt":
            return super()._command(words)
        args = words[2:]
        match words[1]:
            case "polling_interval":
                if not self.started:
                    raise ToolError("OpenOCD 0.12 crashes here")
                self.poll_s = int(args[0]) / 1000
            case "setup":
                self.setup, self.changed = (int(args[0], 0), int(args[1], 0), args[2].encode()), True
            case "stop":
                if self.setup is None:
                    raise ToolError("rtt: Not configured")
                self.started = self.polling = False
            case "start":
                self._start_rtt()
            case "channels":
                if self.block is None:
                    raise ToolError("rtt: Control block not available")
                self._log.append(f"Channels: up=1, down=1\nUp-channels:\n0: Terminal {UP_SIZE} 0\n"
                                 f"Down-channels:\n0: Terminal {DOWN_SIZE} 0")
            case "server":
                self._serve(int(args[1]), int(args[2]) if args[0] == "start" else None)
        return ""

    def _memory(self, address: int, size: int) -> bytes:
        if not self.fw.powered:
            raise ToolError("Failed to read memory")
        with self.fw.lock:
            return bytes(self.fw.ram[address - RAM : address - RAM + size])

    def _start_rtt(self) -> None:
        if self.started:
            return  # also when polling has ended after an error
        if self.block is None or self.changed:
            base, size, ident = self.setup
            self.searches += 1
            at = self._memory(base, size).find(ident)
            self.block, self.changed = (base + at if at >= 0 else None), False
            self._log.append(f"rtt: Searching for control block '{ident.decode()}'")
            if self.block is None:
                self._log.append("rtt: No control block found")
                return
            self._log.append(f"rtt: Control block found at {self.block:#x}")
        self.channels = struct.unpack("<I", self._memory(self.block + 16, 4))[0]
        self.started = self.polling = True

    def _timer(self) -> None:
        while not self.done.wait(0.005):
            if self.fw.powered and time.monotonic() >= self.fw.reads_input_at:
                self.fw.take_input()
                self.fw.reads_input_at = time.monotonic() + self.fw.input_every
            if not (self.polling and self.channels and self.clients) or time.monotonic() < self.polled_at + self.poll_s:
                continue
            self.polled_at = time.monotonic()
            try:
                self._memory(self.block, 24)
                with self.fw.lock:
                    up, data = self.block + 24, b""
                    while self.fw.word(up + 8) and (r := self.fw.word(up + 16)) != self.fw.word(up + 12):
                        data += self._memory(self.fw.word(up + 4) + r, 1)
                        self.fw.word(up + 16, (r + 1) % UP_SIZE)
            except ToolError:
                self.polling = False  # and still "started"
                continue
            for client in self.clients if data else []:
                client.sendall(data)

    def _serve(self, port: int, channel: int | None) -> None:
        if channel is None:
            if server := self.servers.pop(port, None):
                server.shutdown()
                server.server_close()
            return
        ocd = self

        class Handler(socketserver.BaseRequestHandler):
            def handle(self) -> None:
                ocd.clients.append(self.request)
                try:
                    while data := self.request.recv(1024):
                        ocd._input(data)
                finally:
                    ocd.clients.remove(self.request)

        self.servers[port] = socketserver.ThreadingTCPServer(("127.0.0.1", port), Handler)
        self.servers[port].daemon_threads = True
        threading.Thread(target=self.servers[port].serve_forever, args=(0.02,), daemon=True).start()

    def _input(self, data: bytes) -> None:
        with self.fw.lock:
            down = self.block + 48
            for byte in data:
                w = self.fw.word(down + 12)
                if (w + 1) % DOWN_SIZE == self.fw.word(down + 16):
                    return  # full: the rest is lost, without a word
                self.fw.ram[self.fw.word(down + 4) - RAM + w] = byte
                self.fw.word(down + 12, (w + 1) % DOWN_SIZE)


@pytest.fixture
def firmware(sim):
    fw = RttFirmware()
    fw.device, sim.device._write = sim.device, fw.write
    sim.device.reset("hard")
    return fw


@pytest.fixture
def openocd(sim, firmware):
    server = RttOpenOcd(sim._probe_request, firmware)
    server.start()
    yield server
    server.close()


@pytest.fixture
def profiles(tmp_path, openocd, unused_tcp_port, monkeypatch):
    monkeypatch.setattr(rtt, "SEARCH_STEP", 0x1000)  # a quarter of the RAM here
    root = tmp_path / "profiles"
    shutil.copytree(REPO_PROFILES, root)
    path = root / "targets" / "dummy-device.yaml"
    data = yaml.safe_load(path.read_text())
    data["capabilities"]["flash"] = {"driver": "openocd", "resource": "ocd"}
    data["capabilities"]["console"] = {"driver": "openocd-rtt", "resource": "ocd", "rtt_port": unused_tcp_port,
                                       "ram": {"base": RAM, "size": "16K"}}
    path.write_text(yaml.safe_dump(data))
    bench = root / "benches" / "dummy.yaml"
    data = yaml.safe_load(bench.read_text())
    data["resources"]["ocd"] = {"type": "debug_probe", "backend": "openocd", "host": "127.0.0.1",
                                "port": openocd.port}
    bench.write_text(yaml.safe_dump(data))
    return root


@pytest.fixture
def unused_tcp_port():
    with socketserver.TCPServer(("127.0.0.1", 0), None) as server:
        return server.server_address[1]


def _expect(lab, pattern: str, timeout: float = 5) -> str:
    out = lab.console_expect("dummy-device", pattern, timeout)
    assert out.ok, (out.summary, out.error)
    return out.data["match"]


def test_console_over_rtt(lab, sim, firmware, openocd):
    """Boot log, input longer than the target's buffer, a power cut, other firmware with its block
    elsewhere, and firmware without RTT."""
    name = "dummy-device"
    assert lab.describe_target(name).data["capabilities"]["console"]["selected"] == "openocd-rtt"

    # what the last boot left in the buffer can be read, but isn't taken for the output of a reset
    while not sim.device.running:
        time.sleep(0.01)
    assert lab.reset(name, "halt").ok
    assert not lab.console_expect(name, "dummy-device ready", 0.3).ok
    assert "dummy-device ready" in lab.console_read(name, since=0).data["text"]

    assert lab.ensure_state(name, "app").ok  # build, flash, reset and the console's boot banner
    long_line = "version" + " " * 60 + "x"
    assert lab.console_send(name, long_line).ok
    assert _expect(lab, r"fw=\S+ hw=\d") == "fw=1.0.0 hw=1"
    firmware.reads_input_at = time.monotonic() + 60  # a halted core: the input isn't taken for sent
    assert lab.console_send(name, "version").error["code"] == "timeout"
    firmware.reads_input_at = 0.0

    # a command that restarts the firmware: its buffers are new, and the input counts as sent
    assert lab.console_send(name, "x").ok  # so that the positions aren't at 0, as they are in a new buffer
    take_input = firmware.take_input
    firmware.take_input = lambda: firmware.word(firmware.at + 60) != firmware.word(firmware.at + 64) and firmware.init()
    assert lab.console_send(name, "version").ok
    firmware.take_input = take_input

    # a power cut fails OpenOCD's polling, which it doesn't take up again by itself
    firmware.powered = False
    while openocd.polling:
        time.sleep(0.01)
    firmware.powered = True
    assert lab.reset(name, "hard").ok
    _expect(lab, "dummy-device ready")

    # other firmware: its control block is somewhere else, across two pieces of the search
    firmware.at = RAM + 0x2000 - 8
    assert lab.reset(name, "hard").ok
    _expect(lab, "dummy-device ready")
    searches = openocd.searches
    time.sleep(1.2)
    assert openocd.searches == searches  # found: the RAM isn't searched again and again

    # no RTT in the firmware: the error says so
    sim.device.halt()
    firmware.ram[:] = bytes(RAM_SIZE)
    time.sleep(2.5)
    silent = lab.console_expect(name, "dummy-device ready", 0.2)
    assert "no RTT control block ('SEGGER RTT') in RAM at 0x20000000" in silent.error["details"]["hint"], silent
    assert lab.console_send(name, "version").error["code"] == "resource_unavailable"

    # the firmware is there again: input goes to it at once, without waiting for the next search
    sim.device.reset("hard")
    while not sim.device.running:
        time.sleep(0.01)
    assert lab.console_send(name, "version").ok


def test_the_boot_after_a_power_cycle(lab, sim, firmware, openocd, profiles):
    """The target has booted before the probe is back and the console opens: what it wrote is still in
    its buffer and counts as output of the power cycle."""

    class Outlet(Backend, PowerSwitch):
        PROVIDES = frozenset({"power"})

        def set(self, on: bool) -> None:
            firmware.powered = on
            if on:
                sim.device.reset("hard")
                while not sim.device.running:
                    time.sleep(0.01)

        def state(self) -> bool:
            return firmware.powered

    lab.registry.register("backends", "outlet", Outlet)
    target = profiles / "targets" / "dummy-device.yaml"
    data = yaml.safe_load(target.read_text())
    data["capabilities"]["power"] = {"driver": "outlet", "powers": ["ocd"]}
    target.write_text(yaml.safe_dump(data))
    lab.reload()
    assert lab.power("dummy-device", "cycle", 0.1).ok
    _expect(lab, "dummy-device ready")


def test_fast_output(lab, firmware, openocd):
    """More than OpenOCD would read in time at its own pace."""
    assert lab.reset("dummy-device", "hard").ok
    _expect(lab, "dummy-device ready")
    for i in range(100):  # 4 KB at 30 KB/s through a buffer of 1 KB
        firmware.write(f"line {i:03d} of the measurement, padded out\r\n")
        time.sleep(0.0013)
    _expect(lab, "line 099")
    text = lab.console_read("dummy-device", since=0, max_chars=100_000).data["text"]
    assert text.count("of the measurement") == 100


def test_a_crashed_session_and_a_lost_openocd(lab, openocd, unused_tcp_port):
    openocd._serve(unused_tcp_port, 0)  # the RTT server a killed EmbeddedRig left behind
    assert lab.reset("dummy-device", "hard").ok
    _expect(lab, "dummy-device ready")
    assert unused_tcp_port in openocd.servers
    for client in list(openocd.clients):
        client.shutdown(2)
    lost = lab.console_expect("dummy-device", "never", 2)
    assert lost.error["code"] == "resource_unavailable" and "closed the RTT connection" in lost.summary, lost
    lab.close()
    assert unused_tcp_port not in openocd.servers  # its port is free again
