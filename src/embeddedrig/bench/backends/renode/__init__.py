"""Renode backend: flash, reset and power a simulated MCU through a running Renode's monitor.

Renode runs as a service of its own (``renode --disable-xwt --port 1234``), like OpenOCD on a
bench host; this backend talks to its monitor over TCP. Opening a session selects the target's
machine by its name (``machine``), so several targets can share one Renode. When the machine
doesn't exist yet (or, without a name, when Renode has no machine at all), the session creates
it: it runs the platform script the profile names (if any), then the ``setup`` commands (e.g. a
UART socket terminal, or the whole machine: ``mach create`` and ``machine
LoadPlatformDescription``), so the UART is there before the core opens the console to catch the
output of the first flash. Machines in one Renode share its TCP ports: give each target's socket
terminals their own.

Profile parameters::

    flash:
      driver: renode
      resource: sim
      machine: STM32L072                               # the name the script or setup creates
      script: "@scripts/single-node/stm32l072.resc"   # optional: a Renode path (@...) or URL
      setup:                                           # monitor commands after the script
        - emulation CreateServerSocketTerminal 3456 "uart" false
        - connector Connect sysbus.lpuart1 uart
      timeout: 60                                      # per monitor command, seconds
    reset: { via: flash }

    # bench resource
    sim: { type: simulator, backend: renode, host: renode, port: 1234 }

**Flash** pauses the machine, sets ``$bin`` to the image, loads it, resets the machine and
starts it. Images are files that Renode reads at the same path (a shared volume, as for
OpenOCD): an ELF file, or an Intel HEX file such as a bootloader merged with an application.
An ELF file is loaded again on every later reset, including one the firmware requests itself
(the ``reset`` macro), since Renode sets up the CPU from it. A HEX file is written once, like a
real flash that keeps its content across resets, so what the firmware writes to its flash (an
update its bootloader installs) survives them; the machine then has to boot from its flash on
its own, e.g. with the flash mapped where the CPU reads its vector table after a reset. There is
no verify (the loaded image is the file).

**Matches** (``ensure_image``) hashes, in Renode's own Python, the memory where the image's
segments go (an ELF file's loadable segments at their load addresses, a HEX file's records) and
compares it with the image: so a flash the firmware changed itself (an update) doesn't match.
Segments in the board's RAM (``memory.ram``) are left out, as the firmware changes them.
**Erase** writes the erased value 0xFF over the board's flash (``memory.flash``; Renode's flash
reads 0 where nothing was written), forgets the ELF image a reset would load, and leaves the
machine's CPUs halted, as a halt reset does, until the next flash.

**Reset**: ``hard`` and ``soft`` reset the machine and keep it running; ``halt`` leaves its
CPUs halted until the next flash or reset. RAM keeps its content across a reset, as on a board.

**Power** (``power: { via: flash }``): off halts the machine's CPUs; on clears the RAM the board
profile declares (``memory.ram``; Renode itself keeps RAM across a reset), resets the machine,
which reloads an ELF image and keeps a HEX image's flash, and lets its CPUs run. On when it
already runs does nothing. The state is what this session last did (flash and reset power the
machine on, a halted one too), else whether Renode runs the machine and its CPUs.

Every command acts on the target's own machine, so targets can share one Renode: a machine
that is off still runs, with its CPUs halted, because Renode keeps the machines of one emulation
in step, and one that is paused (``pause`` stops them all, ``machine Pause`` holds the others'
time) would stop the others too. Flash, power on and erase pause the machine for a moment only.
A machine the session creates is off until it is flashed or powered on. While no CPU of the
emulation runs, the emulation is paused (its virtual time would run ahead of the host's, and
then stand still once a CPU runs again), and started again with the first one.

The console is the ``serial_console`` backend on that UART socket terminal, reached as
``socket://host:port``.
"""

from __future__ import annotations

import hashlib
import re
import socket
import struct
import threading
import time
from pathlib import Path
from typing import Any, Self

from embeddedrig.bench.backends.base import Backend
from embeddedrig.bench.capabilities.flash import Flasher, FlashReport
from embeddedrig.bench.capabilities.power import PowerSwitch
from embeddedrig.bench.capabilities.reset import ResetKind, Resetter
from embeddedrig.core.errors import (
    ConfigError,
    InvalidArgument,
    NotSupported,
    OperationTimeout,
    ResourceUnavailable,
    ToolFailed,
)
from embeddedrig.core.host import HostContext

MONITOR_PORT = 1234
LOADERS = {".elf": "LoadELF", ".hex": "LoadHEX"}  # by file suffix
NO_MACHINE = "monitor"  # the prompt's name while no machine is selected
LINGER_S = 2.0  # an idle monitor connection stays open this long for the next operation


def monitor_address(config: dict[str, Any]) -> tuple[str, int] | None:
    resource = config.get("resource") or {}
    if resource.get("host") in (None, ""):
        return None
    return str(resource["host"]), int(resource.get("port") or MONITOR_PORT)


class RenodeBackend(Backend, Flasher, Resetter, PowerSwitch):
    PROVIDES = frozenset({"flash", "reset", "power"})
    RESOURCE_TYPES = frozenset({"simulator"})
    PRIORITY = 30

    def __init__(self, config: dict[str, Any], ctx: HostContext) -> None:
        super().__init__(config, ctx)
        address = monitor_address(config)
        if address is None:
            raise ResourceUnavailable("the renode backend needs a resource with the monitor's host (and port)")
        self.address = address
        self.name = str(config["machine"]) if config.get("machine") else None
        self.script = config.get("script")
        self.setup = [str(c) for c in config.get("setup") or []]
        self.timeout = float(config.get("timeout", 60))
        self.ram = _region(config, "ram")
        self.flash_region = _region(config, "flash")
        self._powered: bool | None = None  # what this session last did; None: ask Renode
        self._link = _link(address)
        with _links_lock:
            self._link.users += 1
        try:
            with self._monitor():  # creates the machine (and its UART) if Renode has none yet
                pass
        except BaseException:
            self.close()
            raise

    def close(self) -> None:
        link, self._link = getattr(self, "_link", None), None
        if link is None:
            return
        with _links_lock:
            link.users -= 1
            last = link.users == 0
        if last:  # nothing of ours uses this Renode any more: let other clients in now
            with link.lock:
                link.close()

    @classmethod
    def check_available(cls, ctx: HostContext, config: dict[str, Any]) -> str | None:
        address = monitor_address(config)
        if address is None:  # also keeps driver: auto from choosing Renode for a real board
            return "needs a simulator resource with the Renode monitor's host (and port)"
        link = _link(address)
        if link.ready():  # this process talks to that Renode already
            return None
        try:
            # Renode's monitor serves one client at a time and frees the slot late after an
            # operation, so a busy Renode can take a few seconds to accept the next one.
            sock = socket.create_connection(address, timeout=5)
        except OSError as exc:
            return f"Renode not reachable at {address[0]}:{address[1]} ({exc.strerror or exc})"
        with link.lock:  # the session that follows the check takes this connection
            link.adopt(sock)
        return None

    # -- Flasher -----------------------------------------------------------------------
    def flash(
        self, image: Path, *, erase: bool = False, verify: bool = True, base_address: int | None = None
    ) -> FlashReport:
        loader = LOADERS.get(image.suffix.lower())
        if loader is None:
            raise InvalidArgument(f"renode loads ELF and HEX images; {image.name} is neither")
        if any(c.isspace() for c in str(image)):
            raise InvalidArgument(f"renode cannot load a path with spaces: {image}")
        started = time.monotonic()
        if erase:
            self.erase()
        with self._monitor() as mon:
            mon.run("machine Pause")
            mon.run(f"$bin=@{image}")
            # every later reset reloads an ELF image; a HEX image stays in flash as written
            mon.run(f'macro reset "{"sysbus LoadELF $bin" if loader == "LoadELF" else ""}"')
            mon.run(f"sysbus {loader} $bin")
            _restart(mon)
        self._powered = True
        size = image.stat().st_size if image.exists() else 0
        return FlashReport(image, size, False, time.monotonic() - started, running=True)

    def erase(self) -> None:
        if self.flash_region is None:
            raise NotSupported(
                "renode erases the board's flash: the board profile declares no memory.flash",
                hint="add memory: { flash: { base: ..., size: ... } } to the board profile",
            )
        base, size = self.flash_region
        with self._monitor() as mon:
            mon.run("machine Pause")
            mon.run('macro reset ""')  # a reset no longer loads the last ELF image
            mon.run(
                'python "from System import Array, Byte; a = Array.CreateInstance(Byte, '
                f'{size}); Array.Fill[Byte](a, Byte(255)); self.Machine.SystemBus.WriteBytes(a, {base:#x})"'
            )
            _restart(mon, halted=True)
        self._powered = True  # halted, as a halt reset leaves it

    def matches(self, image: Path, *, base_address: int | None = None) -> bool | None:
        if image.suffix.lower() not in LOADERS or not image.exists():
            return None
        segments = [(a, d) for a, d in _segments(image) if not self._in_ram(a)]
        if not segments:
            return None
        ranges = ", ".join(f"({a:#x}, {len(d)})" for a, d in segments)
        with self._monitor() as mon:
            out = mon.run(
                'python "import hashlib; sb = self.Machine.SystemBus; print \' \'.join('
                "hashlib.sha256(str(bytearray(sb.ReadBytes(a, n)))).hexdigest() "
                f'for a, n in [{ranges}])"'
            )
        return out.split() == [hashlib.sha256(d).hexdigest() for _, d in segments]

    def _in_ram(self, address: int) -> bool:
        return self.ram is not None and self.ram[0] <= address < self.ram[0] + self.ram[1]

    # -- Resetter ----------------------------------------------------------------------
    def reset(self, kind: ResetKind = "hard") -> None:
        with self._monitor() as mon:
            _restart(mon, halted=kind == "halt")
        self._powered = True  # a halted machine is still powered

    # -- PowerSwitch -------------------------------------------------------------------
    def set(self, on: bool) -> None:
        if on and self.state():
            return
        with self._monitor() as mon:
            if on:
                mon.run("machine Pause")
                if self.ram is not None:  # before the reset, which may load RAM from an ELF
                    mon.run(f"sysbus ZeroRange {self.ram[0]:#x} {self.ram[1]:#x}")
                _restart(mon)
            else:
                mon.run(_HALT.format(True))
                _settle(mon)
        self._powered = on

    def state(self) -> bool | None:
        if self._powered is not None:
            return self._powered
        with self._monitor() as mon:
            paused = mon.run("machine IsPaused").strip().lower() == "true"
            halted = mon.run('python "print all(c.IsHalted for c in self.Machine.SystemBus.GetCPUs())"') == "True"
        return not paused and not halted

    def _monitor(self) -> _Monitor:
        return _Monitor(self.address, self.timeout, self.name, self.script, self.setup)


_HALT = 'python "for c in self.Machine.SystemBus.GetCPUs(): c.IsHalted = {}"'  # Renode's reset keeps it


def _restart(mon: _Monitor, *, halted: bool = False) -> None:
    """Reset the machine and run it, with its CPUs halted or not."""
    mon.run("machine Reset")
    mon.run(_HALT.format(halted))
    mon.run("machine Start")
    _settle(mon)


def _settle(mon: _Monitor) -> None:
    """Run the emulation while a CPU in it runs, else pause it. No machine's time runs before the
    emulation starts (a new Renode); and with every CPU halted, its virtual time runs ahead of the
    host's (11 s in 3 s), to stand still after the next power on until the host has caught up."""
    halted = 'python "print all(c.IsHalted for m in emulationManager.CurrentEmulation.Machines for c in m.SystemBus.GetCPUs())"'
    idle = mon.run(halted) == "True"
    started = mon.run('python "print emulationManager.CurrentEmulation.IsStarted"') == "True"
    if idle and started:
        mon.run("pause")
    elif not idle and not started:
        mon.run("start")


def _region(config: dict[str, Any], name: str) -> tuple[int, int] | None:
    """A memory region of the board (``memory.ram``, ``memory.flash``) as (base, size), if the
    board profile declares it."""
    region = ((config.get("board") or {}).get("memory") or {}).get(name) or {}
    if region.get("base") is None or region.get("size") is None:
        return None
    return _number(region["base"]), _number(region["size"])


def _segments(image: Path) -> list[tuple[int, bytes]]:
    """Where an ELF or Intel HEX image puts its bytes: (address, data), contiguous runs."""
    data = image.read_bytes()
    chunks = _elf_segments(data, image.name) if image.suffix.lower() == ".elf" else _hex_records(data, image.name)
    runs: list[tuple[int, bytearray]] = []
    for address, chunk in sorted(chunks):
        if runs and runs[-1][0] + len(runs[-1][1]) == address:
            runs[-1][1].extend(chunk)
        else:
            runs.append((address, bytearray(chunk)))
    return [(a, bytes(d)) for a, d in runs]


def _elf_segments(data: bytes, name: str) -> list[tuple[int, bytes]]:
    """The loadable segments of an ELF file at their load (physical) addresses, as Renode's
    LoadELF puts them."""
    if data[:4] != b"\x7fELF" or data[4] not in (1, 2) or data[5] not in (1, 2):
        raise InvalidArgument(f"{name} is not an ELF file")
    wide, order = data[4] == 2, "<" if data[5] == 1 else ">"
    try:
        (phoff,) = struct.unpack_from(order + ("Q" if wide else "I"), data, 0x20 if wide else 0x1C)
        entsize, count = struct.unpack_from(order + "HH", data, 0x36 if wide else 0x2A)
        out = []
        for i in range(count):
            at = phoff + i * entsize
            if wide:
                kind, _, offset, _, paddr, filesz = struct.unpack_from(order + "IIQQQQ", data, at)
            else:
                kind, offset, _, paddr, filesz = struct.unpack_from(order + "IIIII", data, at)
            if kind == 1 and filesz:  # PT_LOAD with bytes in the file
                out.append((paddr, data[offset : offset + filesz]))
    except struct.error as exc:
        raise InvalidArgument(f"{name}: truncated ELF file") from exc
    return out


def _hex_records(data: bytes, name: str) -> list[tuple[int, bytes]]:
    """The data records of an Intel HEX file, at their full addresses."""
    base, out = 0, []
    for number, line in enumerate(data.decode(errors="replace").splitlines(), 1):
        line = line.strip()
        if not line:
            continue
        try:
            record = bytes.fromhex(line[1:]) if line.startswith(":") else b""
        except ValueError:
            record = b""
        if len(record) < 5 or len(record) != record[0] + 5 or sum(record) & 0xFF:
            raise InvalidArgument(f"{name}: line {number} is not an Intel HEX record")
        kind, payload = record[3], record[4:-1]
        if kind == 0:
            out.append((base + int.from_bytes(record[1:3], "big"), payload))
        elif kind == 1:
            break
        elif kind == 2:
            base = int.from_bytes(payload, "big") << 4
        elif kind == 4:
            base = int.from_bytes(payload, "big") << 16
    return out


def _number(value: Any) -> int:
    """``0x20000000``, ``20K``, ``2M`` or an integer."""
    if isinstance(value, int):
        return value
    text = str(value).strip().upper()
    scale = {"K": 1024, "M": 1024 * 1024}.get(text[-1:], 1)
    try:
        return int(text[:-1] if scale > 1 else text, 0) * scale
    except ValueError as exc:
        raise ConfigError(f"board memory: not a size or address: {value!r}") from exc


class _Link:
    """This process's connection to one Renode's monitor, over telnet: each command is echoed,
    its output ends at the prompt ``(machine-name)``, and errors are printed in red.

    Renode serves one monitor client at a time; a second one connects but waits for its prompt
    until the first has gone, and each new connection can wait up to a second (a retransmitted
    SYN) while Renode frees the last one's slot. So the sessions of this process share one
    connection, which stays open between operations and closes after ``LINGER_S`` without one
    (or when the last backend on it closes): operations in quick succession reuse it, and other
    clients of the same Renode get their turn soon after.
    """

    PROMPT = re.compile(rb"\x1b\[[0-9;]*m\(([^)\r\n]*)\) \x1b\[0m")
    ERROR = b"\x1b[;031m"
    ANSI = re.compile(r"\x1b\[[0-9;]*m")

    def __init__(self, address: tuple[str, int]) -> None:
        self.address = address
        self.lock = threading.RLock()  # held for a whole session (_Monitor)
        self.users = 0  # backends that use this Renode
        self.sock: socket.socket | None = None
        self.machine = ""  # the current machine, from the last prompt
        self.timeout = 60.0
        self._prompted = False  # the first prompt of this connection was read
        self._in_sync = True  # no command is half done
        self._buf = b""
        self._timer: threading.Timer | None = None

    # -- the connection ----------------------------------------------------------------
    def open(self, timeout: float) -> None:
        """Make the connection ready for a command; the caller holds ``lock``."""
        self.timeout = timeout
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
        if self.sock is not None and not self._alive():
            self.close()  # Renode restarted, or dropped us
        if self.sock is None:
            host, port = self.address
            try:
                self.sock = socket.create_connection(self.address, timeout=timeout)
            except OSError as exc:
                raise ResourceUnavailable(
                    f"Renode not reachable at {host}:{port}: {exc.strerror or exc}",
                    hint="check that the Renode service runs with its monitor on that port (renode --port)",
                ) from exc
            self._prompted, self._buf = False, b""
        self.sock.settimeout(timeout)
        if not self._prompted:
            # A new connection gets telnet negotiation, and a prompt only after a line.
            self._in_sync = False
            self._send(b"\n")
            self.machine = self._until_prompt(0)[1]
            self._prompted = self._in_sync = True

    def adopt(self, sock: socket.socket) -> None:
        """Keep ``sock``, connected by an availability check, for the next session."""
        if self.sock is not None and self._alive():
            sock.close()  # another session opened one meanwhile
            return
        self.close()
        self.sock, self._prompted, self._in_sync, self._buf = sock, False, True, b""
        self.done()

    def done(self) -> None:
        """A session ended: close a connection left mid-command, else keep it for ``LINGER_S``."""
        if self.sock is None:
            return
        if not self._in_sync:
            self.close()
            return
        self._timer = threading.Timer(LINGER_S, self._close_if_idle)
        self._timer.daemon = True
        self._timer.start()

    def ready(self) -> bool:
        """Whether this process holds a live connection (or uses it right now)."""
        if not self.lock.acquire(blocking=False):
            return True
        try:
            return self.sock is not None and self._alive()
        finally:
            self.lock.release()

    def close(self) -> None:
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
        if self.sock is not None:
            self.sock.close()
            self.sock = None

    def _close_if_idle(self) -> None:
        if not self.lock.acquire(blocking=False):
            return  # in use: that session's end starts the next wait
        try:
            if self._timer is not None and self._timer is threading.current_thread():
                self.close()
        finally:
            self.lock.release()

    def _alive(self) -> bool:
        assert self.sock is not None
        try:
            self.sock.setblocking(False)
            return self.sock.recv(1, socket.MSG_PEEK) != b""  # b"": closed by Renode
        except BlockingIOError:
            return True
        except OSError:
            return False
        finally:
            if self.sock is not None:
                self.sock.settimeout(self.timeout)

    # -- commands ----------------------------------------------------------------------
    def run(self, command: str) -> str:
        """Run ``command``; return its output, or raise ``ToolFailed`` with Renode's error."""
        assert self.sock is not None
        self._in_sync = False
        self._send(command.encode() + b"\n")
        echo = command.encode() + b"\n\r"
        start = self._wait_for(echo)
        raw, self.machine = self._until_prompt(start)
        self._in_sync = True
        text = self.ANSI.sub("", raw.decode(errors="replace")).replace("\r", "").strip()
        if self.ERROR in raw:
            raise ToolFailed(f"Renode: {command}: {text}", machine=self.machine)
        return text

    def _wait_for(self, marker: bytes) -> int:
        """Read until ``marker`` (the echo) arrives; return where its output starts."""
        while (i := self._buf.find(marker)) < 0:
            self._recv()
        return i + len(marker)

    def _until_prompt(self, start: int) -> tuple[bytes, str]:
        """Read until a prompt after ``start``; return the output before it and the machine."""
        while (m := self.PROMPT.search(self._buf, start)) is None:
            self._recv()
        out, self._buf = self._buf[start : m.start()], self._buf[m.end() :]
        return out, m.group(1).decode(errors="replace")

    def _send(self, data: bytes) -> None:
        assert self.sock is not None
        try:
            self.sock.sendall(data)
        except OSError as exc:
            raise ResourceUnavailable(f"Renode at {self._where}: {exc.strerror or exc}") from exc

    def _recv(self) -> None:
        assert self.sock is not None
        try:
            chunk = self.sock.recv(65536)
        except TimeoutError as exc:
            raise OperationTimeout(f"Renode at {self._where} did not answer within {self.timeout:g} s") from exc
        except OSError as exc:
            raise ResourceUnavailable(f"Renode at {self._where}: {exc.strerror or exc}") from exc
        if not chunk:
            raise ResourceUnavailable(f"Renode at {self._where} closed the connection (did it crash?)")
        self._buf += chunk

    @property
    def _where(self) -> str:
        return f"{self.address[0]}:{self.address[1]}"


_links: dict[tuple[str, int], _Link] = {}
_links_lock = threading.Lock()


def _link(address: tuple[str, int]) -> _Link:
    with _links_lock:
        return _links.setdefault(address, _Link(address))


class _Monitor:
    """A session on Renode's monitor with the target's machine selected: it creates the
    machine if Renode lacks it, and holds this process's connection (``_Link``) until it ends."""

    def __init__(
        self, address: tuple[str, int], timeout: float, name: str | None, script: str | None, setup: list[str]
    ) -> None:
        self.address = address
        self.timeout = timeout
        self.name = name
        self.script = script
        self.setup = setup
        self.link = _link(address)

    @property
    def machine(self) -> str:
        return self.link.machine

    def __enter__(self) -> Self:
        self.link.lock.acquire()
        try:
            self.link.open(self.timeout)
            if self.name is not None and self.machine != self.name:
                try:
                    self.run(f'mach set "{self.name}"')
                except ToolFailed:
                    pass  # no such machine yet: created below
            if self.machine == NO_MACHINE or (self.name is not None and self.machine != self.name):
                self._create()
        except BaseException:
            self.__exit__()
            raise
        return self

    def _create(self) -> None:
        host, port = self.address
        wanted = f"the machine '{self.name}'" if self.name else "a machine"
        if not self.script and not self.setup:
            raise ToolFailed(f"Renode at {host}:{port} lacks {wanted}, and the profile names no script or setup")
        before = self.machine
        if self.script:
            self.run(f"include {self.script}")
        for command in self.setup:
            self.run(command)
        if self.machine in (NO_MACHINE, before) or (self.name is not None and self.machine != self.name):
            raise ToolFailed(
                f"the profile's script and setup should create {wanted}; Renode's current machine is "
                f"'{self.machine}'",
                hint="name the machine the setup creates (mach create \"...\") in the profile's 'machine'",
            )
        self.run(_HALT.format(True))  # off until flashed or powered on, should another target start Renode

    def __exit__(self, *exc: object) -> None:
        try:
            self.link.done()
        finally:
            self.link.lock.release()

    def run(self, command: str) -> str:
        """Run ``command``; return its output, or raise ``ToolFailed`` with Renode's error."""
        return self.link.run(command)
