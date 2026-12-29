"""embedded-debugger-mcp backend: the ``debug`` capability through `embedded-debugger-mcp
<https://github.com/adancurusul/embedded-debugger-mcp>`_, our fork with a plain-GDB backend
(``third_party/embedded-debugger-mcp``, built with ``cargo build --release``; decision 0006).

Each session starts the binary as a child process, speaks MCP to it over stdio as a client
(``client``) and connects it to the core's GDB server with its plain-GDB backend: the bench
OpenOCD (a port per core) or Renode's GDB server. Its tools, and how their answers read, are in
``tools``. Profile::

    capabilities:
      debug: { driver: embedded-debugger-mcp }
    gdb: { resource: probe, port: 3333, elf: elf }   # where it connects; one entry per core

Optional parameters: ``exe`` (the binary's path or name, default ``embedded-debugger-mcp`` on
``PATH``; the capability's bench resource may name it too), ``timeout`` (per tool call, default
15 s), ``connect_timeout`` (start and connect, default 30 s), ``chip`` (what the debugger calls
the target, default the board's MCU part; only a label for the plain-GDB backend).

The session's directory holds the debugger's configuration, written for each session from the
target's safety (``safety.allow``): memory writes only with ``debug.write_memory``, flash erase
only with ``debug.flash_erase``. Its log and stderr go there too.
"""

from __future__ import annotations

from collections.abc import Collection
from pathlib import Path
from typing import Any

from embeddedrig.bench.backends.base import Backend
from embeddedrig.bench.backends.embedded_debugger_mcp import tools
from embeddedrig.bench.backends.embedded_debugger_mcp.client import StdioMcpClient
from embeddedrig.bench.capabilities.debug import (
    CoreStatus,
    Debugger,
    DebugSession,
    FaultEvidence,
    GdbServer,
    ToolResult,
)
from embeddedrig.core.errors import ToolFailed
from embeddedrig.core.host import HostContext

EXE = "embedded-debugger-mcp"
BUILD_HINT = ("build it in third_party/embedded-debugger-mcp with cargo build --release (target dir outside "
              "the repo), then put it on PATH or set 'exe' to its path")

# Config::default() of the submodule's commit (`embedded-debugger-mcp config generate`), every
# section required; the safety switches and the log file are filled in per session.
CONFIG = """\
[server]
max_sessions = 1
session_timeout_seconds = 86400

[debugger]
default_speed_khz = 4000
connection_timeout_ms = 5000
retry_count = 3
probe_discovery_timeout_ms = 2000
halt_on_connect = true
reset_on_connect = false
connect_under_reset = false
default_reset_type = "hardware"

[rtt]
buffer_size = 1024
poll_interval_ms = 10
max_channels = 16
scan_timeout_ms = 1000
scan_memory = true
scan_ram_only = true

[memory]
max_read_size = 65536
max_write_size = 4096
cache_enable = true
cache_size = 1048576

[flash]
default_erase_timeout_ms = 30000
default_program_timeout_ms = 60000
verify_after_program = true
allow_erase = {flash_erase}
max_binary_size = 10485760

[security]
allow_flash_erase = {flash_erase}
allow_memory_write = {memory_write}
restrict_memory_access = false
allowed_file_paths = []
max_file_size = 10485760

[targets]

[logging]
level = "info"
format = "text"
timestamp_format = "rfc3339"
include_location = false
include_thread_names = false
file = {log}
"""
MAX_READ = 65536  # memory.max_read_size above


def _params(config: dict[str, Any]) -> dict[str, Any]:
    resource = {k: v for k, v in (config.get("resource") or {}).items() if k not in ("type", "backend")}
    return {**resource, **{k: v for k, v in config.items() if k not in ("resource", "board")}}


def _toml_string(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


class EmbeddedDebuggerMcpBackend(Backend, Debugger):
    PROVIDES = frozenset({"debug"})
    PRIORITY = 20
    SETTINGS = frozenset({"exe", "timeout", "connect_timeout", "chip"})

    def __init__(self, config: dict[str, Any], ctx: HostContext) -> None:
        super().__init__(config, ctx)
        params = _params(config)
        name = str(params.get("exe") or EXE)
        self.exe = ctx.which(name) or name
        self.timeout = float(params.get("timeout", 15))
        self.connect_timeout = float(params.get("connect_timeout", 30))
        mcu = (config.get("board") or {}).get("mcu") or {}
        self.chip = str(params.get("chip") or mcu.get("part") or "cortex-m")

    @classmethod
    def check_available(cls, ctx: HostContext, config: dict[str, Any]) -> str | None:
        exe = str(_params(config).get("exe") or EXE)
        if ctx.which(exe) is None:
            return f"executable '{exe}' not found on PATH ({BUILD_HINT})"
        return None

    def attach(self, server: GdbServer, workdir: Path, *, allowed: Collection[str] = ()) -> DebugSession:
        workdir.mkdir(parents=True, exist_ok=True)
        config = workdir / "config.toml"
        config.write_text(CONFIG.format(
            memory_write=str(tools.MEMORY_WRITE in allowed).lower(),
            flash_erase=str(tools.FLASH_ERASE in allowed).lower(),
            log=_toml_string(str(workdir / "debugger.log")),
        ))
        client = StdioMcpClient(
            self.exe, ["--config", str(config)], cwd=workdir, stderr=workdir / "stderr.log",
            timeout=self.connect_timeout, name=EXE,
        )
        try:
            text = client.call("connect", {
                "probe_selector": "auto",  # required, a label for the gdb backend
                "target_chip": server.chip or self.chip,
                "backend": "gdb",
                "openocd_address": server.address,
                "halt_after_connect": True,
            }, self.connect_timeout)
            return _Session(client, tools.session_id(text), server, self.timeout)
        except BaseException:
            client.close()
            raise


def _halted_core(evidence: dict[str, Any], what: str) -> dict[str, Any]:
    """diagnose_fault's PC, SP and LR; it reports nulls for what it can't read, which on the
    plain-GDB backend is everything while the core runs."""
    core = evidence["core"]
    if any(v is None for v in core.values()):
        raise ToolFailed(f"embedded-debugger-mcp read no {what}: the core runs", hint="halt it first (debug_halt)")
    return core


class _Session(DebugSession):
    def __init__(self, client: StdioMcpClient, session_id: str, server: GdbServer, timeout: float) -> None:
        self.client, self.session_id, self.server, self.timeout = client, session_id, server, timeout

    def _call(self, tool: str, **args: Any) -> str:
        return self.client.call(tool, {"session_id": self.session_id, **args}, self.timeout)

    def status(self) -> CoreStatus:
        st = tools.status(self._call("get_status"))
        lr = None
        if st["state"] == "halted":  # get_status has no LR; diagnose_fault reads it with PC and SP
            lr = tools.evidence(self._call("diagnose_fault"))["core"]["lr"]
        return CoreStatus(st["state"], st["pc"], st["sp"], lr, st["halt_reason"])

    def halt(self) -> None:
        tools.halted(self._call("halt"))

    def resume(self) -> None:
        tools.resumed(self._call("run"))

    def step(self) -> None:
        tools.halted(self._call("step"), "step")

    def set_breakpoint(self, address: int) -> None:  # breakpoint_type: "hardware", its default
        tools.breakpoint("set_breakpoint", self._call("set_breakpoint", address=f"0x{address:08X}"), address)

    def clear_breakpoint(self, address: int) -> None:
        tools.breakpoint("clear_breakpoint", self._call("clear_breakpoint", address=f"0x{address:08X}"), address)

    def registers(self) -> dict[str, int]:
        # no tool reads the register file: diagnose_fault reads PC, SP and LR
        core = _halted_core(tools.evidence(self._call("diagnose_fault")), "registers")
        return {k: int(v) for k, v in core.items()}

    def read_memory(self, address: int, size: int) -> bytes:
        text = self._call("read_memory", address=f"0x{address:08X}", size=size, format="hex")
        return tools.memory(text, address, size)

    def fault(self) -> FaultEvidence:
        ev = tools.evidence(self._call("diagnose_fault"))
        _halted_core(ev, "fault registers")
        notes = [ev["note"]] if ev.get("note") else []
        frames: list[dict[str, Any]] = []
        in_exception = None
        if self.server.elf is not None:
            unwound = tools.unwound(self._call("unwind_exception", elf_path=str(self.server.elf)))
            frames, in_exception = unwound["frames"], unwound["in_exception"]
            notes += [unwound["note"]] if unwound.get("note") else []
        else:
            notes.append("no ELF for this core: the exception frame was not unwound")
        return FaultEvidence({**ev["scb"], **ev["core"]}, ev["flags"], frames, in_exception, notes)

    def tool_safety(self, tool: str) -> str | None:
        return tools.safety(tool)

    def call(self, tool: str, args: dict[str, Any]) -> ToolResult:
        tools.safety(tool)
        args = {k: v for k, v in args.items() if k != "session_id"}
        text = self._call(tool, **args)
        return ToolResult(text, tools.parse(tool, text, args))

    def close(self) -> None:
        try:
            warning = tools.detach_warning(self._call("disconnect"))
        finally:
            self.client.close()
        if warning:
            raise ToolFailed(f"embedded-debugger-mcp detached, but releasing the core failed: {warning}")
