"""RTT console through a running OpenOCD: a console over the debug probe, without a UART.

The firmware writes its output into a buffer in its RAM (SEGGER RTT; Zephyr's
``CONFIG_USE_SEGGER_RTT``), OpenOCD reads it through the probe while the core runs, and offers it on
a TCP port. The probe resource is the running OpenOCD that also flashes (``openocd`` backend).

Profile parameters::

    console:
      driver: openocd-rtt
      resource: probe              # { type: debug_probe, backend: openocd, host: openocd, port: 6666 }
      channel: 0                   # RTT channel, up and down
      rtt_port: 9090               # the TCP port OpenOCD serves the channel on, on the same host
      ram: { base: 0x20000000, size: 128K }   # where to search; default: the board's memory.ram
      id: "SEGGER RTT"             # the control block's identifier
      target: stm32h7x.cpu0        # which of OpenOCD's targets, for several cores; default: its current one
      eol: "\\n"

``rtt_port`` must be reachable from here, as the Tcl port is (OpenOCD's ``bindto``, a published
container port). Give each target of one OpenOCD its own; OpenOCD has one RTT source at a time.

Behaviour of OpenOCD 0.12 that this backend works around (``src/rtt/rtt.c``, ``src/target/rtt.c``):

- After a failed read (a reset, a power cut) it stops polling, but still counts as started, so
  ``rtt start`` alone does nothing; and it looks for the control block only once. So every
  ``CHECK_S`` the block's identifier is read again: still there, polling is restarted; gone, as
  after flashing other firmware, the RAM is searched again.
- It writes as much as fits into the target's down-buffer (16 bytes by default) and drops the
  rest without a word. So input is sent in pieces of what the buffer holds, each once the
  firmware has read the one before.

Unlike a UART, RTT has a memory: what the firmware wrote before the console opened is still in its
buffer. Opening the console waits for it, so the output of the reset or flash that follows starts
after it.
"""

from __future__ import annotations

import contextlib
import re
import socket
import threading
import time
from typing import Any

from embeddedrig.bench.backends.base import Backend, memory_region
from embeddedrig.bench.backends.buffered_console import DEFAULT_BUFFER, BufferedConsole
from embeddedrig.bench.backends.openocd import OpenOcdBackend, _TclClient, tcl_address
from embeddedrig.bench.capabilities.console import ExpectMatch
from embeddedrig.core.errors import (
    ConfigError,
    EmbeddedRigError,
    ExpectMismatch,
    OperationTimeout,
    ResourceUnavailable,
)
from embeddedrig.core.host import HostContext

RTT_PORT = 9090
CHECK_S = 1.0  # how often the control block is looked at
SEARCH_MAX_S = 5.0  # a search reads the whole RAM through the probe: back off to this while it fails
HISTORY_S = 0.3  # OpenOCD polls every 0.1 s: what was in the target's buffer has arrived by then
INPUT_S = 2.0  # how long the firmware may take to read a piece of input
_BUFFER = 24  # bytes of a buffer's description: name, address, size, write and read position, flags
_FOUND = re.compile(r"[Cc]ontrol block found at (0x[0-9a-fA-F]+)")
_DOWN = re.compile(r"Down-channels:\s*\n(.*)", re.DOTALL)


class OpenOcdRttBackend(BufferedConsole, Backend):
    PROVIDES = frozenset({"console"})
    RESOURCE_TYPES = frozenset({"debug_probe"})
    SETTINGS = frozenset({"channel", "rtt_port", "id", "target", "timeout", "buffer", "ram"})

    def __init__(self, config: dict[str, Any], ctx: HostContext) -> None:
        super().__init__(config, ctx)
        address, ram = tcl_address(config), _ram(config)
        if address is None:
            raise ResourceUnavailable("the openocd-rtt console needs a probe resource that is a running OpenOCD")
        if ram is None:
            raise ConfigError("the openocd-rtt console needs the RAM to search: ram here, or the board's memory.ram")
        self.ram = ram
        self.channel = int(config.get("channel", 0))
        self.port = int(config.get("rtt_port", RTT_PORT))
        self.ident = str(config.get("id", "SEGGER RTT"))
        self.target = config.get("target")
        self.timeout = float(config.get("timeout", 60))  # a flash keeps OpenOCD busy that long
        self.block: str | None = None  # the control block's address, once found
        self._down_size = 0
        self._down_at = 0  # address of the channel's down-buffer description
        self._lock = threading.RLock()  # one command at a time, and the block's place as a whole
        self._ocd = _TclClient(address, self.timeout)
        self._ocd.__enter__()
        self._sock: socket.socket | None = None
        self._closing = threading.Event()
        try:
            if self.target:  # the current target belongs to this connection, not to the others
                self._tcl(f"targets {self.target}")
            self._tcl(f"rtt server stop {self.port}", check=False)  # one that a crashed session left
            self._tcl(f"rtt server start {self.port} {self.channel}")
            self._look()
            self._sock = socket.create_connection((address[0], self.port), timeout=5)
            self._sock.settimeout(0.05)
        except OSError as exc:
            self._disconnect()
            raise ResourceUnavailable(
                f"OpenOCD's RTT port {address[0]}:{self.port} is not reachable: {exc.strerror or exc}",
                hint="rtt_port must be open from here: OpenOCD's bindto, or a published container port",
            ) from exc
        except BaseException:
            self._disconnect()
            raise
        self._start(f"rtt://{address[0]}:{self.port}", int(config.get("buffer", DEFAULT_BUFFER)))
        if self.block:
            time.sleep(HISTORY_S)
        self._watcher = threading.Thread(target=self._watch, daemon=True, name=f"console {self.path} check")
        self._watcher.start()

    @classmethod
    def check_available(cls, ctx: HostContext, config: dict[str, Any]) -> str | None:
        if tcl_address(config) is None:
            return "needs a probe resource that is a running OpenOCD (backend: openocd, with a host)"
        if _ram(config) is None:
            return "needs the RAM to search for RTT's control block: ram, or memory.ram in the board profile"
        return OpenOcdBackend.check_available(ctx, config)

    # -- Console -----------------------------------------------------------------------
    def send(self, data: str) -> None:
        if self.block is None:
            raise ResourceUnavailable(self._missing())
        super().send(data)

    def expect(self, pattern: str, timeout: float, since: int | None = None) -> ExpectMatch:
        try:
            return super().expect(pattern, timeout, since)
        except ExpectMismatch as exc:
            if self.block is None:
                exc.details.setdefault("hint", self._missing())
            raise

    def close(self) -> None:
        self._closing.set()
        super().close()
        self._watcher.join(timeout=2)  # OpenOCD may be busy with a flash; closing the socket ends the wait
        if not self._watcher.is_alive():
            with contextlib.suppress(EmbeddedRigError):
                self._tcl("rtt stop", check=False)
                self._tcl(f"rtt server stop {self.port}", check=False)
        self._disconnect()

    def _missing(self) -> str:
        base, size = self.ram
        return (f"no RTT control block ({self.ident!r}) in RAM at {base:#010x}, {size} bytes: does the firmware "
                "use RTT, and has it started?")

    # -- the port ----------------------------------------------------------------------
    def _receive(self) -> bytes:
        assert self._sock is not None
        try:
            data = self._sock.recv(4096)
        except TimeoutError:
            return b""
        if not data:
            raise ConnectionError("OpenOCD closed the RTT connection")
        return data

    def _transmit(self, data: bytes) -> None:
        assert self._sock is not None
        if self._down_size < 2:
            raise ResourceUnavailable(f"the firmware has no input buffer on RTT channel {self.channel}")
        step = self._down_size - 1  # a ring buffer keeps one byte free
        end = self._positions()[0]
        for at in range(0, len(data), step):
            piece = data[at : at + step]
            self._sock.sendall(piece)
            end = (end + len(piece)) % self._down_size
            deadline = time.monotonic() + INPUT_S
            while self._positions() != (end, end):
                if time.monotonic() > deadline:
                    raise OperationTimeout(
                        f"the firmware has not read its RTT input within {INPUT_S:g} s: is the core halted?",
                        sent=at, bytes=len(data),
                    )

    def _positions(self) -> tuple[int, int]:
        """How far OpenOCD has written into the down-buffer and the firmware has read from it."""
        written, read = self._words(self._down_at + 12, 2)
        return written, read

    def _words(self, address: int, count: int) -> list[int]:
        text = self._tcl(f"read_memory {address:#x} 32 {count}")
        try:
            words = [int(word, 0) for word in text.split()]
        except ValueError:
            words = []
        if len(words) != count:
            raise ResourceUnavailable(f"OpenOCD can't read the RTT control block: {text.strip()}")
        return words

    def _close_port(self) -> None:
        if self._sock is not None:
            self._sock.close()

    def _disconnect(self) -> None:
        self._close_port()
        self._ocd.__exit__()

    # -- the control block -------------------------------------------------------------
    def _run(self, command: str) -> tuple[bool, str]:
        with self._lock:
            return self._ocd.run(command)

    def _tcl(self, command: str, *, check: bool = True) -> str:
        ok, text = self._run(command)
        if check and not ok:
            raise ResourceUnavailable(f"OpenOCD: '{command}' failed: {text.strip()}")
        return text

    def _look(self) -> None:
        """Keep OpenOCD polling the control block: where it was, or wherever it is now."""
        with self._lock:
            if self.block and self._ident_at(self.block):
                self._tcl("rtt stop", check=False)
                self._tcl("rtt start", check=False)
                return
            self._tcl("rtt stop", check=False)
            self._tcl(f'rtt setup {self.ram[0]:#x} {self.ram[1]:#x} "{self.ident}"')
            found = _FOUND.search(self._tcl("rtt start", check=False))
            self.block = found[1] if found else None
            if self.block:
                self._down_size = self._down_buffer()
                up_channels = self._words(int(self.block, 0) + 16, 1)[0]
                self._down_at = int(self.block, 0) + 24 + _BUFFER * (up_channels + self.channel)

    def _ident_at(self, address: str) -> bool:
        ident = self.ident.encode()
        ok, text = self._run(f"read_memory {address} 8 {len(ident)}")
        try:
            return ok and bytes(int(word, 0) for word in text.split()) == ident
        except ValueError:
            return False

    def _down_buffer(self) -> int:
        """The size of the channel's input buffer on the target (``0: Terminal 16 0``); 0: none."""
        section = _DOWN.search(self._tcl("rtt channels", check=False))
        row = re.search(rf"^{self.channel}: .* (\d+) \d+\s*$", section[1], re.MULTILINE) if section else None
        return int(row[1]) if row else 0

    def _watch(self) -> None:
        wait = CHECK_S
        while not self._closing.wait(wait):
            try:
                self._look()
            except EmbeddedRigError:
                if self._error or self._closing.is_set():
                    return  # OpenOCD is gone: the reader says so
            wait = CHECK_S if self.block else min(wait * 1.5, SEARCH_MAX_S)


def _ram(config: dict[str, Any]) -> tuple[int, int] | None:
    memory = {"ram": config["ram"]} if config.get("ram") else (config.get("board") or {}).get("memory")
    return memory_region(memory, "ram")
