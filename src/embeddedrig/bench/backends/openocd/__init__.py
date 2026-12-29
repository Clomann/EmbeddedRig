"""OpenOCD backend: flash, erase, verify and reset through OpenOCD.

It reaches OpenOCD in one of two ways:

- **One run per operation** (default): starts ``openocd`` with the profile's config scripts;
  every command ends with ``shutdown``, so OpenOCD never stays running as a server.
- **A running OpenOCD**, when the probe resource is one (``backend: openocd`` and ``host``):
  sends each operation to the Tcl RPC port (``port``, default 6666) of an OpenOCD that keeps running and owns the probe, such
  as an OpenOCD service on a bench host. Its own config selects adapter and target, so
  ``interface_cfg``, ``target_cfg`` and ``speed`` are not used, and no ``openocd`` executable
  is needed here. Images must be readable at the same path on the OpenOCD host (a shared
  volume).

Profile parameters::

    flash:
      driver: openocd
      resource: probe                    # its 'serial' selects the adapter, if given
      interface_cfg: interface/stlink.cfg
      target_cfg: target/stm32h7x.cfg    # required unless the resource is a running OpenOCD
      speed: 4000                        # optional, kHz
      base_address: 0x08000000           # for .bin images; default: board memory.flash.base
      # or, for several cores: slots: { cm7: { base_address: ..., image: ... }, cm4: { ... } }
      commands: { ... }                  # optional overrides, see bench/backends/cli_tool.py
    reset: { via: flash }

    # bench resource of a running OpenOCD
    probe: { type: debug_probe, backend: openocd, host: openocd, port: 6666 }

Reset kinds map to ``reset run`` (hard, soft) and ``reset halt``.

An address that no flash bank of OpenOCD's config covers is only a warning to it: it skips that
part of the image and still reports success, or fails in the verify step that follows. Here
flashing fails then, and the error names the address.

Bench status asks a running OpenOCD to ``poll`` the target (``check_present``): its Tcl port
keeps answering when the probe is gone, unplugged or with its power cut.

A running OpenOCD is shared with debuggers. If its config keeps the global
``bench_gdb_attached`` at 1 while GDB is attached, every operation fails with ``target_busy``
instead of disturbing the debug session. The variable is set after the halt: OpenOCD rejects a
connection whose attach handler fails and sends no detach event for it, so a variable set before
would stay at 1::

    set ::bench_gdb_attached 0
    foreach t [target names] {
        $t configure -event gdb-attach { halt 1000; set ::bench_gdb_attached 1 }
        $t configure -event gdb-detach { set ::bench_gdb_attached 0 }
    }
"""

from __future__ import annotations

import re
import socket
import subprocess
from pathlib import Path
from typing import Any, ClassVar, Self

from embeddedrig.bench.backends.cli_tool import CliToolBackend, Template, render
from embeddedrig.core.errors import (
    EmbeddedRigError,
    NotSupported,
    OperationTimeout,
    ResourceUnavailable,
    TargetBusy,
    ToolFailed,
)
from embeddedrig.core.host import HostContext

TCL_PORT = 6666
BUSY_VARIABLE = "::bench_gdb_attached"

_NO_BANK = re.compile(r"no flash bank found for address (0x[0-9a-fA-F]+)")

_SETUP = [
    "{exe}",
    "-f", "{interface_cfg}",
    ["-c", "adapter serial {serial}"],
    "-f", "{target_cfg}",
    ["-c", "adapter speed {speed}"],
]


def _session(*commands: str) -> list[Any]:
    return [*_SETUP, *[part for c in commands for part in ("-c", c)]]


def tcl_address(config: dict[str, Any]) -> tuple[str, int] | None:
    """Host and Tcl port of a running OpenOCD, if the probe resource is one.

    Only a resource of backend ``openocd`` counts: another backend's ``host`` and ``port``
    (such as the dummy probe's) speak a different protocol.
    """
    resource = config.get("resource") or {}
    if resource.get("backend") != "openocd" or resource.get("host") in (None, ""):
        return None
    return str(resource["host"]), int(resource.get("port") or TCL_PORT)


class OpenOcdBackend(CliToolBackend):
    EXE = "openocd"
    PRIORITY = 20
    REQUIRED = ("interface_cfg", "target_cfg")
    COMMANDS: ClassVar[dict[str, Template]] = {
        "flash": _session("program {image_tcl} {address} {verify_word} exit"),
        "verify": _session("init", "reset halt", "verify_image {image_tcl} {address}", "reset run", "shutdown"),
        "erase": _session("init", "reset halt", "flash erase_sector 0 0 last", "shutdown"),
        "reset_hard": _session("init", "reset run", "shutdown"),
        "reset_soft": _session("init", "reset run", "shutdown"),
        "reset_halt": _session("init", "reset halt", "shutdown"),
    }
    # Commands for a running OpenOCD, sent one by one; the first that fails ends the operation.
    TCL_COMMANDS: ClassVar[dict[str, list[str]]] = {
        "flash": ["program {image_tcl} {address} {verify_word}"],
        "verify": ["verify_image {image_tcl} {address}"],
        "erase": ["reset halt", "flash erase_sector 0 0 last"],
        "reset_hard": ["reset run"],
        "reset_soft": ["reset run"],
        "reset_halt": ["reset halt"],
    }

    def __init__(self, config: dict[str, Any], ctx: HostContext) -> None:
        super().__init__(config, ctx)
        self.address = tcl_address(config)

    @classmethod
    def check_available(cls, ctx: HostContext, config: dict[str, Any]) -> str | None:
        address = tcl_address(config)
        if address is None:
            return super().check_available(ctx, config)
        try:
            with socket.create_connection(address, timeout=5):  # it may be busy, e.g. searching RTT's block
                return None
        except OSError as exc:
            return f"OpenOCD not reachable at {address[0]}:{address[1]} ({exc.strerror or exc})"

    @classmethod
    def check_present(cls, ctx: HostContext, config: dict[str, Any]) -> str | None:
        """For a running OpenOCD, whether it reaches the target through its probe: its Tcl port
        answers even when the probe is gone (unplugged, its power cut). ``poll`` reads the
        target's debug status and fails then ("Fail reading CTRL/STAT register")."""
        reason = cls.check_available(ctx, config)
        address = tcl_address(config)
        if reason or address is None:
            return reason
        try:
            with _TclClient(address, timeout=5) as ocd:
                ok, text = ocd.run("poll")
        except EmbeddedRigError as exc:
            return str(exc)
        if ok:
            return None
        first = next((line for line in text.splitlines() if line.strip()), "poll failed")
        return f"OpenOCD at {address[0]}:{address[1]} answers, but doesn't reach the target through its probe: {first}"

    @classmethod
    def _variables(cls, config: dict[str, Any]) -> dict[str, Any]:
        variables = super()._variables(config)
        variables.setdefault("interface_cfg", "interface/stlink.cfg")
        return variables

    def image_vars(self, image: Path, base_address: int | None = None) -> dict[str, Any]:
        out = super().image_vars(image, base_address)
        out["address"] = out["base_address"] or ""  # OpenOCD adds an address to ELF/hex too
        return out

    def verify_vars(self, verify: bool) -> dict[str, Any]:
        return {"verify_word": "verify" if verify else ""}

    def _run(self, op: str, *, check: bool, **extra: Any) -> subprocess.CompletedProcess[str]:
        proc = self._run_program(op, **extra) if self.address is None else self._run_tcl(op, **extra)
        if op == "flash" and not extra.get("verify_word") and _NO_BANK.search(proc.stdout):
            proc.returncode = proc.returncode or 1  # part of the image wasn't written, and nothing verified it
        if check and proc.returncode != 0:
            raise self.failure(op, proc)
        return proc

    def failure(self, op: str, proc: subprocess.CompletedProcess[str]) -> ToolFailed:
        """An address without a flash bank is the cause of what OpenOCD says last (a checksum
        mismatch), so the error names that."""
        error = super().failure(op, proc)
        addresses = list(dict.fromkeys(_NO_BANK.findall(proc.stdout)))
        if not addresses:
            return error
        return ToolFailed(
            f"openocd {op} failed: no flash bank found for address {', '.join(addresses[:4])}",
            **error.details,
            hint="OpenOCD's config doesn't cover the flash bank at that address "
            "(for a dual-bank STM32H7: set DUAL_BANK 1 before the target script)",
        )

    def _run_program(self, op: str, **extra: Any) -> subprocess.CompletedProcess[str]:
        return super()._run(op, check=False, **extra)

    def _run_tcl(self, op: str, **extra: Any) -> subprocess.CompletedProcess[str]:
        assert self.address is not None
        if op not in self.TCL_COMMANDS:
            raise NotSupported(f"openocd backend has no '{op}' command", available=sorted(self.TCL_COMMANDS))
        commands = render(self.TCL_COMMANDS[op], {**self.variables, **extra}, op)
        with _TclClient(self.address, self.timeout) as ocd:
            if ocd.call(f"set {BUSY_VARIABLE}").strip() == "1":
                host, port = self.address
                raise TargetBusy(
                    f"the probe is busy: a debugger is attached to OpenOCD at {host}:{port}",
                    hint="detach the debugger (GDB) and retry; if none is attached, a rejected connection left "
                    f"{BUSY_VARIABLE} set: restart OpenOCD",
                )
            output, code = [], 0
            for command in commands:
                ok, text = ocd.run(command)
                output.append(text.rstrip("\n"))
                if not ok:
                    code = 1
                    break
        return subprocess.CompletedProcess(commands, code, "\n".join(o for o in output if o))


class _TclClient:
    """OpenOCD's Tcl RPC: a script per request and a reply, each terminated by 0x1a."""

    EOM = b"\x1a"

    def __init__(self, address: tuple[str, int], timeout: float) -> None:
        self.address = address
        self.timeout = timeout
        self.sock: socket.socket | None = None

    def __enter__(self) -> Self:
        host, port = self.address
        try:
            self.sock = socket.create_connection(self.address, timeout=self.timeout)
        except OSError as exc:
            raise ResourceUnavailable(
                f"OpenOCD not reachable at {host}:{port}: {exc.strerror or exc}",
                hint="check that the OpenOCD service runs and that the probe resource's host and port point at it",
            ) from exc
        return self

    def __exit__(self, *exc: object) -> None:
        if self.sock is not None:
            self.sock.close()

    def run(self, command: str) -> tuple[bool, str]:
        """Run ``command``; return whether it succeeded and what it printed or the error."""
        code = self.call(f"catch {{capture {{{command}}}}} ::embeddedrig_out").strip()
        return code == "0", self.call("set ::embeddedrig_out")

    def call(self, script: str) -> str:
        assert self.sock is not None
        host, port = self.address
        try:
            self.sock.sendall(script.encode() + self.EOM)
            reply = b""
            while not reply.endswith(self.EOM):
                chunk = self.sock.recv(65536)
                if not chunk:
                    raise ResourceUnavailable(f"OpenOCD at {host}:{port} closed the connection")
                reply += chunk
        except TimeoutError as exc:
            raise OperationTimeout(f"OpenOCD at {host}:{port} did not answer within {self.timeout:g} s") from exc
        except OSError as exc:
            raise ResourceUnavailable(f"OpenOCD at {host}:{port}: {exc.strerror or exc}") from exc
        return reply[: -len(self.EOM)].decode(errors="replace")
