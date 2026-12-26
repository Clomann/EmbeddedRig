"""A fake ``embedded-debugger-mcp`` executable: the debugger MCP server without a GDB server.

It mirrors our fork of embedded-debugger-mcp at the submodule's commit (``3c32dbe``,
``third_party/embedded-debugger-mcp``) for the tools EmbeddedRig's backend uses, with the
plain-GDB backend (``connect`` with ``backend: "gdb"``):

- the command line: ``embedded-debugger-mcp [--config FILE] [serve]`` serves MCP over stdio;
  a config file that doesn't parse, or lacks a section or key, ends the process with an error
  (``src/config.rs``: ``Config`` and its sections have no serde defaults)
- the tools ``connect``, ``disconnect``, ``get_status``, ``halt``, ``run``, ``step``,
  ``set_breakpoint``, ``clear_breakpoint``, ``read_memory``, ``diagnose_fault`` and
  ``unwind_exception``, with their argument names and defaults
  (``src/tools/types.rs``) and their result texts (``src/tools/debugger_tools/management.rs``,
  ``target_control.rs``, ``memory.rs``, ``diagnostics.rs``, ``formatting.rs``)
- failures as JSON-RPC errors with code -32603 and the fork's messages, as rmcp sends
  ``McpError::internal_error``; a running core refuses memory and register access, and
  ``diagnose_fault`` then reports nulls (``src/backend/gdb_backend.rs``)
- the plain-GDB backend's behaviour: attaching halts the core (``halt_after_connect: false``
  runs it again), the stop reason as ``describe_stop`` words it, breakpoints and steps only on a
  halted core, ``disconnect`` removes the breakpoints and leaves the core running

Differences: ``read_memory`` formats ``hex`` only; ``unwind_exception`` needs an existing file
as ``elf_path`` but reads no DWARF, so its frames have no file and line; ``step`` executes
nothing: it moves the PC on by 2, one Thumb instruction. Nor does a core reach a breakpoint by
itself: a test hits one through ``Cores.update``, as a GDB server reports the stop.

The cores live in a JSON state file (``$FAKE_EDM_STATE``), by GDB server address::

    {"127.0.0.1:3333": {"running": true, "halt_reason": null,
                        "registers": {"pc": "0x08000100", "sp": "0x20001000", "lr": "0x08000201"},
                        "memory": {"0x08000000": "<hex bytes>", "0xE000ED00": "..."},
                        "breakpoints": ["0x08000120"]}}

An address that isn't there refuses the connection, as a GDB server that doesn't listen.
Tests put a core into a state, such as a fault (the fault status registers and a stacked frame
in its memory), by writing the file; the fake only halts and runs it. Every start (its argv and
the config file's content) and every tool call is appended to ``$FAKE_EDM_LOG`` (JSON lines),
when set. Install a wrapper with ``install_fake_embedded_debugger_mcp(dir, cores)`` and put
``dir`` first on ``PATH``. POSIX only.
"""

from __future__ import annotations

import argparse
import errno
import json
import os
import sys
import time
import tomllib
import uuid
from pathlib import Path
from typing import Any

EXE = "embedded-debugger-mcp"
SOURCE_COMMIT = "3c32dbe"
INTERNAL_ERROR = -32603
# Config's sections and their fields (src/config.rs), as `embedded-debugger-mcp config generate`
# writes them; Option fields (worker_threads, control_block_address, logging.file) may be left out.
CONFIG_KEYS = {
    "server": ["max_sessions", "session_timeout_seconds"],
    "debugger": ["default_speed_khz", "connection_timeout_ms", "retry_count", "probe_discovery_timeout_ms",
                 "halt_on_connect", "reset_on_connect", "connect_under_reset", "default_reset_type"],
    "rtt": ["buffer_size", "poll_interval_ms", "max_channels", "scan_timeout_ms", "scan_memory", "scan_ram_only"],
    "memory": ["max_read_size", "max_write_size", "cache_enable", "cache_size"],
    "flash": ["default_erase_timeout_ms", "default_program_timeout_ms", "verify_after_program", "allow_erase",
              "max_binary_size"],
    "security": ["allow_flash_erase", "allow_memory_write", "restrict_memory_access", "allowed_file_paths",
                 "max_file_size"],
    "targets": [],
    "logging": ["level", "format", "timestamp_format", "include_location", "include_thread_names"],
}
DEFAULT_MAX_READ = 65536
# ARMv7-M System Control Block (diagnostics.rs)
SCB = {"cpuid": 0xE000ED00, "icsr": 0xE000ED04, "shcsr": 0xE000ED24, "cfsr": 0xE000ED28, "hfsr": 0xE000ED2C,
       "mmfar": 0xE000ED34, "bfar": 0xE000ED38}
CFSR_BITS = [(0, "IACCVIOL"), (1, "DACCVIOL"), (3, "MUNSTKERR"), (4, "MSTKERR"), (7, "MMARVALID"),
             (8, "IBUSERR"), (9, "PRECISERR"), (10, "IMPRECISERR"), (11, "UNSTKERR"), (12, "STKERR"),
             (15, "BFARVALID"), (16, "UNDEFINSTR"), (17, "INVSTATE"), (18, "INVPC"), (19, "NOCP"),
             (24, "UNALIGNED"), (25, "DIVBYZERO")]
HFSR_BITS = [(1, "VECTTBL"), (30, "FORCED"), (31, "DEBUGEVT")]
STACKED_LR_OFFSET, STACKED_PC_OFFSET = 0x14, 0x18
_ENTRY = "import sys; from embeddedrig.testing.fake_embedded_debugger_mcp import main; sys.exit(main())"


class Refused(Exception):
    """A tool fails: rmcp's McpError::internal_error with this message."""


def _int(value: Any) -> int:
    return int(value, 0) if isinstance(value, str) else int(value)


class Cores:
    """The cores behind the GDB servers, in the state file; written back as they halt and run."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def load(self) -> dict[str, Any]:
        return json.loads(self.path.read_text()) if self.path.exists() else {}

    def get(self, address: str) -> dict[str, Any] | None:
        return self.load().get(address)

    def update(self, address: str, **changes: Any) -> None:
        state = self.load()
        state.setdefault(address, {}).update(changes)
        # in one step: a test and the fake read this file while the other one writes it
        new = self.path.with_suffix(f".{os.getpid()}.tmp")
        new.write_text(json.dumps(state, indent=2))
        os.replace(new, self.path)


class Session:
    def __init__(self, sid: str, address: str, chip: str) -> None:
        self.sid, self.address, self.chip = sid, address, chip
        self.created = time.time()


class FakeDebugger:
    """The tools' behaviour, with the fork's texts; MCP is wired up in ``serve``."""

    def __init__(self, cores: Cores, config: dict[str, Any]) -> None:
        self.cores = cores
        self.config = config
        self.sessions: dict[str, Session] = {}

    # -- helpers as in the fork ---------------------------------------------------------
    def _session(self, sid: str) -> Session:
        if sid not in self.sessions:
            raise Refused(f"Session '{sid}' not found. Use 'connect' to establish a debug session first.")
        return self.sessions[sid]

    def _core(self, s: Session) -> dict[str, Any]:
        return self.cores.get(s.address) or {}

    def _register(self, s: Session, name: str) -> int:
        core = self._core(s)
        if core.get("running"):
            raise Refused("Internal error: cannot read registers while the target is running; halt it first")
        return _int((core.get("registers") or {}).get(name, 0))

    def _read(self, s: Session, address: int, size: int) -> bytes:
        core = self._core(s)
        if core.get("running"):
            raise Refused("Internal error: cannot read memory while the target is running; halt it first")
        for start, data in (core.get("memory") or {}).items():
            base, content = _int(start), bytes.fromhex(data)
            if base <= address and address + size <= base + len(content):
                return content[address - base: address - base + size]
        raise Refused(f'Memory access failed: read 0x{address:08X} ({size} bytes): "E01"')

    def _word(self, s: Session, address: int) -> int | None:
        try:
            return int.from_bytes(self._read(s, address, 4), "little")
        except Refused:
            return None

    def _reg_opt(self, s: Session, name: str) -> int | None:
        try:
            return self._register(s, name)
        except Refused:
            return None

    def _snapshot(self, s: Session) -> tuple[int, int, bool, str | None]:
        core = self._core(s)
        running = bool(core.get("running"))
        pc = 0 if running else self._register(s, "pc")
        sp = 0 if running else self._register(s, "sp")
        return pc, sp, running, core.get("halt_reason")

    # -- tools ---------------------------------------------------------------------------
    def connect(self, probe_selector: str, target_chip: str, speed_khz: int, connect_under_reset: bool,
                halt_after_connect: bool, backend: str, openocd_address: str) -> str:
        if len(self.sessions) >= self.config["server"]["max_sessions"]:
            raise Refused(f"Session limit exceeded. Maximum {self.config['server']['max_sessions']} sessions allowed.")
        if backend.lower() != "gdb":
            raise Refused(f"the fake knows only backend \"gdb\", not {backend!r}")
        address = openocd_address
        if self.cores.get(address) is None:
            reason = f"{os.strerror(errno.ECONNREFUSED)} (os error {errno.ECONNREFUSED})"
            raise Refused(
                f"Failed to connect to the GDB server at {address}: Connection failed: OpenOCD RSP connect to "
                f"{address}: {reason}. Ensure it is running and listening on that address."
            )
        # GDB servers halt the core when a debugger attaches: '?' answers with a stop reply
        self.cores.update(address, running=False, halt_reason="SIGTRAP")
        if not halt_after_connect:
            self.cores.update(address, running=True, halt_reason=None)
        sid = f"session_{uuid.uuid4()}"
        self.sessions[sid] = Session(sid, address, target_chip)
        return (
            "Debug session established (GDB backend).\n\n"
            f"Session ID: {sid}\n"
            f"GDB server: {address}\n"
            f"Target: {target_chip}\n"
            f"Halted after connect: {str(halt_after_connect).lower()}\n\n"
            "Available: read_memory, write_memory, halt, run, step, reset, breakpoints, diagnose_fault. "
            "Memory, registers and breakpoints need a halted target. reset uses the server's 'monitor "
            "reset halt' (OpenOCD, pyOCD). Flash and RTT require the probe-rs backend. disconnect "
            "removes this session's breakpoints and leaves the target running."
        )

    def disconnect(self, session_id: str) -> str:
        s = self.sessions.pop(session_id, None)
        if s is None:
            raise Refused(f"Session '{session_id}' not found\n\nUse 'connect' to establish a debug session first")
        self.cores.update(s.address, running=True, halt_reason=None, breakpoints=[])  # detach: halt, clear, run
        return (
            "Debug session disconnected successfully\n\n"
            f"Session ID: {session_id}\n"
            f"Probe: gdb@{s.address}\n"
            f"Target: {s.chip}\n"
            f"Duration: {(time.time() - s.created) / 60:.1f} minutes\n\n"
            "probe-rs Session resources have been cleaned up."
        )

    def get_status(self, session_id: str) -> str:
        s = self._session(session_id)
        pc, sp, running, reason = self._snapshot(s)
        return (
            "Debug Session Status\n\n"
            "Core Information:\n"
            f"- PC: 0x{pc:08X}\n"
            f"- SP: 0x{sp:08X}\n"
            f"- State: {'Running' if running else 'Halted'}\n"
            f"- Halt reason: {reason or 'N/A'}\n\n"
            "Session Information:\n"
            f"- ID: {session_id}\n"
            "- Connected: true\n"
            f"- Target: {s.chip}\n"
            f"- Probe: gdb@{s.address}\n"
            f"- Duration: {(time.time() - s.created) / 60:.1f} minutes\n"
        )

    def halt(self, session_id: str) -> str:
        s = self._session(session_id)
        if self._core(s).get("running"):
            self.cores.update(s.address, running=False, halt_reason="SIGINT (interrupted)")
        pc, sp, _, _ = self._snapshot(s)
        return f"Target halted successfully!\n\nSession ID: {session_id}\nPC: 0x{pc:08X}\nSP: 0x{sp:08X}\nState: Halted\n"

    def run(self, session_id: str) -> str:
        s = self._session(session_id)
        self.cores.update(s.address, running=True, halt_reason=None)
        return (
            f"Target resumed execution successfully!\n\nSession ID: {session_id}\nStatus: Running\n\n"
            "The target is now executing code. Use 'halt' to stop execution."
        )

    def step(self, session_id: str) -> str:
        s = self._session(session_id)
        if self._core(s).get("running"):
            raise Refused("Failed to step target: Internal error: cannot step while the target is running; halt it first")
        registers = dict(self._core(s).get("registers") or {})
        registers["pc"] = hex(_int(registers.get("pc", 0)) + 2)
        self.cores.update(s.address, registers=registers, halt_reason="SIGTRAP")
        pc, sp, _, _ = self._snapshot(s)
        return (f"Single step completed successfully!\n\nSession ID: {session_id}\nPC: 0x{pc:08X}\n"
                f"SP: 0x{sp:08X}\nState: Halted\n")

    def set_breakpoint(self, session_id: str, address: str, breakpoint_type: str) -> str:
        if breakpoint_type != "hardware":
            raise Refused(f"Unsupported breakpoint_type '{breakpoint_type}'. Only hardware breakpoints are implemented.")
        start = _address(address)
        s = self._session(session_id)
        if self._core(s).get("running"):
            raise Refused("Failed to set breakpoint: Internal error: cannot set a breakpoint while the target is "
                          "running; halt it first")
        points = set(self._core(s).get("breakpoints") or []) | {f"0x{start:08X}"}
        self.cores.update(s.address, breakpoints=sorted(points))
        return (f"Breakpoint set successfully.\n\nSession ID: {session_id}\nAddress: 0x{start:08X}\n"
                "Type: Hardware breakpoint\n\nThe target will halt when execution reaches this address.")

    def clear_breakpoint(self, session_id: str, address: str) -> str:
        start = _address(address)
        s = self._session(session_id)
        if self._core(s).get("running"):
            raise Refused("Failed to clear breakpoint: Internal error: cannot clear a breakpoint while the target is "
                          "running; halt it first")
        points = set(self._core(s).get("breakpoints") or []) - {f"0x{start:08X}"}
        self.cores.update(s.address, breakpoints=sorted(points))
        return (f"Breakpoint cleared successfully.\n\nSession ID: {session_id}\nAddress: 0x{start:08X}\n\n"
                "The breakpoint has been removed.")

    def read_memory(self, session_id: str, address: str, size: int, format: str) -> str:
        start = _address(address)
        s = self._session(session_id)
        if size == 0:
            raise Refused("Memory read size must be greater than zero.")
        limit = self.config["memory"]["max_read_size"]
        if size > limit:
            raise Refused(f"Memory read size {size} exceeds configured limit {limit}.")
        if format != "hex":
            raise Refused(f"the fake formats memory as hex only, not {format!r}")
        try:
            data = self._read(s, start, size)
        except Refused as exc:
            raise Refused(f"Failed to read memory: {exc}") from None
        return (
            "Memory read completed successfully.\n\n"
            f"Session ID: {session_id}\n"
            f"Address: 0x{start:08X}\n"
            f"Size: {size} bytes\n"
            f"Format: {format}\n\n"
            f"Data:\n{hex_dump(data, start)}"
        )

    def diagnose_fault(self, session_id: str) -> str:
        s = self._session(session_id)
        words = {name: self._word(s, addr) for name, addr in SCB.items()}
        pc, sp, lr = (self._reg_opt(s, r) for r in ("pc", "sp", "lr"))
        cfsr = words["cfsr"]
        mmfar_valid = cfsr is not None and bool(cfsr & 1 << 7)
        bfar_valid = cfsr is not None and bool(cfsr & 1 << 15)
        report = {
            "session": session_id,
            "backend": "gdb",
            "target": s.chip,
            "core": {"pc": _hex(pc), "sp": _hex(sp), "lr": _hex(lr)},
            "scb_raw": {k: _hex(words[k]) for k in ("cfsr", "hfsr", "shcsr", "cpuid", "icsr", "mmfar", "bfar")},
            "cfsr_flags": _flags(cfsr, CFSR_BITS),
            "hfsr_flags": _flags(words["hfsr"], HFSR_BITS),
            "fault_address": {"mmfar": _hex(words["mmfar"]) if mmfar_valid else None,
                              "bfar": _hex(words["bfar"]) if bfar_valid else None},
            "note": "Raw Cortex-M fault evidence. No root cause asserted; reason from the set bits and fault "
                    "address. Values are meaningful only when the core is halted in the fault context.",
        }
        return json.dumps(report, indent=2)

    def unwind_exception(self, session_id: str, elf_path: str) -> str:
        s = self._session(session_id)
        pc, sp, lr = (self._reg_opt(s, r) for r in ("pc", "sp", "lr"))
        in_exception = lr is not None and lr & 0xFFFFFF00 == 0xFFFFFF00
        uses_psp = in_exception and bool(lr & 0x4)
        stacked_pc = stacked_lr = None
        if in_exception and not uses_psp:
            if sp is not None:
                stacked_pc = self._word(s, sp + STACKED_PC_OFFSET)
                stacked_lr = self._word(s, sp + STACKED_LR_OFFSET)
                note = ("Cortex-M exception frame on MSP (bare-metal). Frame role 'faulting-pc' is the "
                        "crashing instruction.")
            else:
                note = "In an exception but SP is unavailable; showing current PC only."
        elif in_exception:
            note = ("Faulting frame is on PSP (RTOS/threaded); this backend cannot read PSP here. Use the "
                    "probe-rs backend for a full backtrace.")
        else:
            note = "Core is not in an exception context (LR is not EXC_RETURN); showing current PC only."
        if not Path(elf_path).is_file():
            raise Refused(f"Failed to load debug info from '{elf_path}': No such file or directory (os error 2)")
        frames = []
        for role, value in (("faulting-pc", stacked_pc), ("caller-lr", stacked_lr), ("current-pc", pc)):
            if value is not None:
                frames.append({"index": len(frames), "role": role, "pc": _hex(value), "file": None, "line": None})
        report = {"session": session_id, "backend": "gdb", "elf": elf_path,
                  "method": "cortex-m exception frame (Level 1)", "in_exception": in_exception,
                  "frames": frames, "note": note}
        return json.dumps(report, indent=2)


def _address(address: str) -> int:
    """``parse_address``: hex with ``0x``, else decimal."""
    text = address.strip()
    try:
        return int(text, 16) if text.lower().startswith("0x") else int(text)
    except ValueError:
        kind = "hex" if text.lower().startswith("0x") else "decimal"
        raise Refused(f"Invalid address '{address}': Invalid {kind} address: invalid digit found in string") from None


def hex_dump(data: bytes, base: int) -> str:
    """``format_memory_data(data, "hex", base)``: 16 bytes a line, a gap after 8, then ASCII."""
    out = []
    for i in range(0, len(data), 16):
        chunk = data[i:i + 16]
        line = f"0x{base + i:08X}: "
        for j, byte in enumerate(chunk):
            line += (" " if j == 8 else "") + f"{byte:02X} "
        if len(chunk) < 16:
            line += " " * ((16 - len(chunk)) * 3 + (1 if len(chunk) <= 8 else 0))
        line += "| " + "".join(chr(b) if 0x20 <= b < 0x7F else "." for b in chunk)
        out.append(line + "\n")
    return "".join(out)


def _hex(value: int | None) -> str | None:
    return None if value is None else f"0x{value:08X}"


def _flags(value: int | None, table: list[tuple[int, str]]) -> list[str]:
    return [] if value is None else [name for bit, name in table if value & 1 << bit]


def load_config(path: str | None) -> dict[str, Any]:
    """``Config::load``: the file must parse and have every section and key; no file means the
    defaults (memory writes on, as upstream ships it)."""
    if path is None:
        return {"server": {"max_sessions": 5}, "memory": {"max_read_size": DEFAULT_MAX_READ},
                "security": {"allow_memory_write": True, "allow_flash_erase": False}}
    try:
        content = Path(path).read_text()
    except OSError as exc:
        raise SystemExit(f'Error: InvalidConfig("Failed to read config file: {exc}")') from None
    try:
        config = tomllib.loads(content)
    except tomllib.TOMLDecodeError as exc:
        raise SystemExit(f'Error: InvalidConfig("Invalid TOML syntax: {exc}")') from None
    for section, keys in CONFIG_KEYS.items():
        if section not in config:
            raise SystemExit(f'Error: InvalidConfig("Invalid TOML syntax: missing field `{section}`")')
        for key in keys:
            if key not in config[section]:
                raise SystemExit(f'Error: InvalidConfig("Invalid TOML syntax: missing field `{key}` in `{section}`")')
    return config


def serve(debugger: FakeDebugger, log: Path | None) -> None:
    from mcp.server.mcpserver import MCPServer
    from mcp.shared.exceptions import MCPError

    server = MCPServer(name="rmcp", version="0.3.2")

    def call(tool: str, args: dict[str, Any]) -> str:
        if log is not None:
            with open(log, "a") as f:
                f.write(json.dumps({"tool": tool, "args": args}) + "\n")
        try:
            return getattr(debugger, tool)(**args)
        except Refused as exc:
            raise MCPError(INTERNAL_ERROR, str(exc)) from None

    @server.tool(description="Connect to a debug probe and target chip")
    def connect(probe_selector: str, target_chip: str, speed_khz: int = 4000, connect_under_reset: bool = False,
                halt_after_connect: bool = True, backend: str = "probe-rs",
                openocd_address: str = "127.0.0.1:3333") -> str:
        return call("connect", {"probe_selector": probe_selector, "target_chip": target_chip, "speed_khz": speed_khz,
                                "connect_under_reset": connect_under_reset, "halt_after_connect": halt_after_connect,
                                "backend": backend, "openocd_address": openocd_address})

    @server.tool(description="Disconnect from a debug session")
    def disconnect(session_id: str) -> str:
        return call("disconnect", {"session_id": session_id})

    @server.tool(description="Get current status of the target CPU and debug session")
    def get_status(session_id: str) -> str:
        return call("get_status", {"session_id": session_id})

    @server.tool(description="Halt the target CPU execution")
    def halt(session_id: str) -> str:
        return call("halt", {"session_id": session_id})

    @server.tool(description="Resume target CPU execution")
    def run(session_id: str) -> str:
        return call("run", {"session_id": session_id})

    @server.tool(description="Execute a single instruction step")
    def step(session_id: str) -> str:
        return call("step", {"session_id": session_id})

    @server.tool(description="Set a breakpoint at the specified address")
    def set_breakpoint(session_id: str, address: str, breakpoint_type: str = "hardware") -> str:
        return call("set_breakpoint", {"session_id": session_id, "address": address,
                                       "breakpoint_type": breakpoint_type})

    @server.tool(description="Clear a breakpoint at the specified address")
    def clear_breakpoint(session_id: str, address: str) -> str:
        return call("clear_breakpoint", {"session_id": session_id, "address": address})

    @server.tool(description="Read memory from the target")
    def read_memory(session_id: str, address: str, size: int, format: str = "hex") -> str:
        return call("read_memory", {"session_id": session_id, "address": address, "size": size, "format": format})

    @server.tool(description="Aggregate crash evidence in one call (Cortex-M SCB fault registers, PC/SP/LR)")
    def diagnose_fault(session_id: str) -> str:
        return call("diagnose_fault", {"session_id": session_id})

    @server.tool(description="Unwind the stack after a crash and map each frame to a source line")
    def unwind_exception(session_id: str, elf_path: str) -> str:
        return call("unwind_exception", {"session_id": session_id, "elf_path": elf_path})

    server.run("stdio")


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    parser = argparse.ArgumentParser(prog=EXE)
    parser.add_argument("-c", "--config")
    parser.add_argument("--log-level")
    parser.add_argument("--version", action="store_true")
    parser.add_argument("command", nargs="?", choices=["serve"])
    args = parser.parse_args(argv)
    if args.version:
        print(f"{EXE} 0.4.0 (fake, {SOURCE_COMMIT})")
        return 0
    config = load_config(args.config)
    log = Path(os.environ["FAKE_EDM_LOG"]) if os.environ.get("FAKE_EDM_LOG") else None
    if log is not None:
        content = Path(args.config).read_text() if args.config else None
        with open(log, "a") as f:
            f.write(json.dumps({"start": argv, "config": content}) + "\n")
    state = Path(os.environ.get("FAKE_EDM_STATE", "embedded-debugger-mcp-state.json"))
    serve(FakeDebugger(Cores(state), config), log)
    return 0


def install_fake_embedded_debugger_mcp(directory: Path, cores: dict[str, dict[str, Any]] | None = None) -> Path:
    """Write an ``embedded-debugger-mcp`` wrapper and the cores' state (``cores``, by GDB server
    address) into ``directory``; starts and calls go to ``calls.jsonl`` there. Return the
    directory."""
    directory.mkdir(parents=True, exist_ok=True)
    state = directory / "cores.json"
    state.write_text(json.dumps(cores or {}, indent=2))
    path = directory / EXE
    path.write_text(
        "#!/bin/sh\n"
        f'export FAKE_EDM_STATE="${{FAKE_EDM_STATE:-{state}}}"\n'
        f'export FAKE_EDM_LOG="${{FAKE_EDM_LOG:-{directory / "calls.jsonl"}}}"\n'
        f'exec "{sys.executable}" -c "{_ENTRY}" "$@"\n'
    )
    path.chmod(0o755)
    return directory


if __name__ == "__main__":
    sys.exit(main())
