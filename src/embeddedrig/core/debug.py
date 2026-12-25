"""Debug sessions on a target's cores, through its ``debug`` capability (decision 0006).

A debug session is a resource session of the target's runtime (key ``("debug", core)``): it
belongs to the lease holder and detaches when the lease goes (``release``, the idle timeout,
``close``). While one is attached, ``flash``, ``reset`` and ``power`` on the target are refused:
they would pull the core away from the debugger.

The mode switch: in ``managed`` mode (the default) EmbeddedRig's own operations debug. In
``direct`` mode a debugger outside EmbeddedRig, such as an IDE's GDB, has the target's GDB
servers: EmbeddedRig keeps the lease for it and refuses its own debug operations, flash, reset
and power until the holder switches back or the lease ends. The mode lives in the runtime, so it
ends with the lease, and goes into the lease's lock files, where other processes see it.

Breakpoints are the session's: set at an address or a symbol of the core's ELF, listed from what
the session set, and gone with the session (the debugger removes them when it detaches).
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from typing import Any

from embeddedrig.bench.capabilities.debug import CoreStatus, DebugSession, FaultEvidence, GdbServer
from embeddedrig.core.config.models import GdbSpec
from embeddedrig.core.cortex_m_fault import decode as decode_fault
from embeddedrig.core.elf import ElfImage, hexaddr, open_elf, parse_address, where
from embeddedrig.core.errors import (
    EmbeddedRigError,
    InvalidArgument,
    NotSupported,
    OperationTimeout,
    TargetBusy,
)
from embeddedrig.core.runtime import TargetRuntime
from embeddedrig.core.target import Target

MODES = ("managed", "direct")
MAX_READ = 4096  # bytes per debug_read_memory: its data is a hex string in the result
BREAKPOINT_ACTIONS = ("set", "clear", "list")
MAX_WAIT = 600.0  # seconds per debug_wait
POLL_S = 0.1  # how often debug_wait asks: GDB servers report a stop when asked next
_KIND = "debug"


@dataclass
class Attached:
    """A session in the runtime's pool, with where it is attached and the core's ELF."""

    session: DebugSession
    server: GdbServer
    warnings: list[str] = field(default_factory=list)  # once per session, e.g. an unreadable ELF
    breakpoints: dict[int, dict[str, Any] | None] = field(default_factory=dict)  # address: where
    _image: ElfImage | None = None
    _opened: bool = False

    @property
    def label(self) -> str:
        return f"core '{self.server.core}'" if self.server.core else "the core"

    def image(self) -> ElfImage | None:
        """The core's ELF, opened on first use; flash is refused while attached, so it stays."""
        if not self._opened and self.server.elf is not None:
            self._opened = True
            try:
                self._image = open_elf(self.server.elf)
            except EmbeddedRigError as err:
                self.warnings.append(f"no symbols: {err}")
        return self._image

    def locate(self, address: int | None) -> dict[str, Any] | None:
        image = self.image() if address is not None else None
        return image.symbolize(address) if image is not None and address is not None else None

    def close(self) -> None:
        self.session.close()


def resolve(a: Attached, at: str | int) -> tuple[int, dict[str, Any] | None]:
    """Where ``at`` is, and its place in the core's ELF: an address (an int, or hex with ``0x``),
    else a symbol of the ELF (``FILE:SYMBOL`` for a static one several files have), with an
    ``+OFFSET`` into it. Code only: a breakpoint on data never hits."""
    text = at.strip() if isinstance(at, str) else at
    if not isinstance(text, str) or text.lower().startswith("0x"):
        address = parse_address(text)
        return address, a.locate(address)
    image = a.image()
    if image is None:
        raise InvalidArgument(f"'{at}' is no address (0x...), and {a.label} has no ELF to look it up in",
                              hint="give its address, or the ELF in the target profile's gdb block")
    m = re.fullmatch(r"(.+?)\+(0x[0-9a-fA-F]+|[0-9]+)", text)
    name, offset = (m.group(1), m.group(2)) if m else (text, "0")
    symbol = image.lookup(name)
    if symbol.type == "object":
        raise InvalidArgument(f"'{name}' is data ({symbol.section}), not code: a breakpoint there never hits")
    address = symbol.address + (int(offset, 16) if offset.lower().startswith("0x") else int(offset))
    return address, a.locate(address)


def placed(address: int, located: dict[str, Any] | None) -> str:
    """``0x... in symbol+0x.. (file:line)``."""
    return f"{hexaddr(address)} in {where(located)}" if where(located) else hexaddr(address)


def breakpoint_list(a: Attached) -> list[dict[str, Any]]:
    return [{"address": hexaddr(k), "location": v} for k, v in sorted(a.breakpoints.items())]


def wait_halted(a: Attached, timeout: float, target: str) -> CoreStatus:
    """The core's status once it halts; ``OperationTimeout`` if it still runs after ``timeout``."""
    deadline = time.monotonic() + timeout
    while True:
        status = a.session.status()
        left = deadline - time.monotonic()
        if status.state == "halted":
            return status
        if left <= 0:
            raise OperationTimeout(f"{target}: {a.label} still runs after {timeout:g} s",
                                   hint="make it reach the breakpoint (a request, a command), or debug_halt")
        time.sleep(min(POLL_S, left))


def cores(t: Target) -> dict[str | None, GdbSpec]:
    """The target's GDB servers by core name (``None``: a target with one, unnamed)."""
    gdb = t.profile.gdb
    if isinstance(gdb, GdbSpec):
        return {None: gdb}
    return dict(gdb or {})


def core_name(t: Target, core: str | None) -> str | None:
    """``core`` checked against the profile's ``gdb`` block; ``None`` for the only core."""
    specs = cores(t)
    if not specs:
        raise NotSupported(f"{t.name} has no GDB server", hint="add a gdb block to the target profile")
    if core is None:
        named = [c for c in specs if c is not None]
        if len(named) > 1:
            raise InvalidArgument(f"{t.name} has several cores: name one", available=sorted(named))
        return next(iter(specs))
    if core not in specs:
        raise InvalidArgument(f"{t.name} has no core '{core}'", available=sorted(c for c in specs if c))
    return core


def key(core: str | None) -> tuple[str, str]:
    return (_KIND, core or "-")


def is_session(pool_key: object) -> bool:
    """Whether a key of the runtime's session pool is a debug session's."""
    return isinstance(pool_key, tuple) and pool_key[:1] == (_KIND,)


def attached(rt: TargetRuntime) -> list[Attached]:
    return rt.sessions.matching(is_session)


def session(rt: TargetRuntime, core: str | None) -> Attached:
    """The attached session on ``core``; refused in direct mode."""
    check_managed(rt, "debugging through EmbeddedRig")
    found = rt.sessions.get(key(core))
    if found is None:
        what = f"core '{core}'" if core else "its core"
        raise InvalidArgument(f"{rt.target.name}: no debug session on {what}", hint="debug_attach first")
    return found


def check_managed(rt: TargetRuntime, what: str) -> None:
    if rt.debug_mode == "direct":
        raise TargetBusy(
            f"{rt.target.name}: {what} is refused in direct debug mode (another debugger has its GDB servers)",
            hint="debug_mode managed once that debugger is done",
        )


def check_free(rt: TargetRuntime, what: str) -> None:
    """Refuse ``what`` (flash, reset, power) while a debugger has the target."""
    check_managed(rt, what)
    sessions = attached(rt)
    if sessions:
        on = ", ".join(a.label for a in sessions)
        raise TargetBusy(
            f"{rt.target.name}: {what} is refused while a debug session is attached ({on})",
            hint="debug_detach first",
        )


def word(value: int | None) -> str | None:
    return None if value is None else hexaddr(value)


def status_data(a: Attached, st: CoreStatus) -> tuple[str, dict[str, Any]]:
    """Summary and data of a core's status, PC and LR symbolized with the core's ELF."""
    data: dict[str, Any] = {
        "core": a.server.core,
        "address": a.server.address,
        "state": st.state,
        "halt_reason": st.halt_reason,
        "pc": word(st.pc),
        "sp": word(st.sp),
        "lr": word(st.lr),
    }
    pc = a.locate(st.pc)
    if pc is not None:
        data["pc_location"] = pc
    if st.lr is not None and st.lr >> 24 != 0xFF:  # not EXC_RETURN: the caller is 2 bytes back
        caller = a.locate((st.lr & ~1) - 2)
        if caller is not None:
            data["lr_caller"] = caller
    if st.state == "running":
        return "running", data
    at = f" in {where(pc)}" if where(pc) else ""
    reason = f", {st.halt_reason}" if st.halt_reason else ""
    return f"halted at {data['pc']}{at}{reason}", data


def fault_data(a: Attached, ev: FaultEvidence) -> tuple[str, dict[str, Any], list[str]]:
    """The debugger's fault evidence, decoded as ``fault_decode`` decodes a log: the fault
    status registers, the faulting PC and the caller (from the exception frame, else the core's
    PC and LR), symbolized with the core's ELF; and the frames it unwound."""
    regs = ev.registers
    frame = {f["role"]: f["pc"] for f in ev.frames if f.get("pc") is not None}
    lines = {
        "CFSR": regs.get("cfsr"),
        "HFSR": regs.get("hfsr"),
        "MMFAR": regs.get("mmfar"),
        "BFAR": regs.get("bfar"),
        "PC": frame.get("faulting-pc", regs.get("pc")),
        "LR": frame.get("caller-lr", regs.get("lr")),
        "SP": regs.get("sp"),
    }
    core_lr = regs.get("lr")
    if "caller-lr" in frame and core_lr is not None:
        lines["EXC_RETURN"] = core_lr
    text = "\n".join(f"{name}: {hexaddr(v)}" for name, v in lines.items() if v is not None)
    image = a.image()
    summary, data, warnings = decode_fault(text, image.symbolize if image is not None else None)
    data["evidence"] = {
        "registers": {k: word(v) for k, v in regs.items()},
        "flags": ev.flags,
        "in_exception": ev.in_exception,
        "frames": [
            {**f, "pc": word(f.get("pc")), **({"location": a.locate(f["pc"])} if image is not None else {})}
            for f in ev.frames
        ],
    }
    return summary, data, ev.notes + warnings
