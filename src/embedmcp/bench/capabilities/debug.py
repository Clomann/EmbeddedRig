"""Debugger interface: sessions on the GDB server of one core.

``Debugger.attach`` connects to the GDB server of one core and returns a ``DebugSession``.
Attaching halts the core (GDB servers halt a core when a debugger attaches). The session stays
until ``close``, which removes what it set and leaves the core running. A target with several
cores has one GDB server, and one session, per core.

Besides the operations below, a session forwards the debugger's own tools by name (``call``).
The backend knows its debugger's tools, so it says which of them the target's safety has to allow
(``tool_safety``) and which the session keeps to itself (its connection).
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Collection
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

RunState = Literal["halted", "running"]


@dataclass(frozen=True)
class GdbServer:
    """Where a session connects: the core's GDB server and the ELF with its symbols."""

    address: str  # host:port
    core: str | None = None  # the target profile's name for the core (None: the target's only one)
    elf: Path | None = None
    chip: str = ""  # what the debugger may call the target, e.g. the board's MCU part


@dataclass(frozen=True)
class CoreStatus:
    state: RunState
    pc: int | None = None  # registers only while halted
    sp: int | None = None
    lr: int | None = None
    halt_reason: str | None = None


@dataclass(frozen=True)
class FaultEvidence:
    """What the core shows about a fault: Cortex-M's fault status registers (CFSR, HFSR, MMFAR,
    BFAR, SHCSR, CPUID, ICSR) and PC, SP, LR (``None``: not read), the set fault bits by name,
    and, with an ELF, the exception frame: the faulting PC and the caller's LR as the debugger
    found them on the stack (``role``, ``pc``, ``file``, ``line``)."""

    registers: dict[str, int | None]
    flags: list[str] = field(default_factory=list)
    frames: list[dict[str, Any]] = field(default_factory=list)
    in_exception: bool | None = None  # None: not unwound
    notes: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class ToolResult:
    """A debugger tool's answer: its text, and what the backend could read from it."""

    text: str
    parsed: Any = None


class DebugSession(ABC):
    """A debugger attached to one core."""

    @abstractmethod
    def status(self) -> CoreStatus: ...

    @abstractmethod
    def halt(self) -> None: ...

    @abstractmethod
    def resume(self) -> None: ...

    @abstractmethod
    def step(self) -> None:
        """Execute one instruction; the core must be halted, and halts again after it."""

    @abstractmethod
    def set_breakpoint(self, address: int) -> None:
        """A hardware breakpoint at ``address``: the core halts when it gets there. The core
        must be halted. Hardware breakpoints are the core's comparators (Cortex-M's FPB, 4 to 8
        of them), so they write neither memory nor flash."""

    @abstractmethod
    def clear_breakpoint(self, address: int) -> None:
        """Remove the breakpoint at ``address``; the core must be halted."""

    @abstractmethod
    def registers(self) -> dict[str, int]:
        """The core registers the debugger can read (at least ``pc``, ``sp``, ``lr``); the core
        must be halted."""

    @abstractmethod
    def read_memory(self, address: int, size: int) -> bytes: ...

    @abstractmethod
    def fault(self) -> FaultEvidence: ...

    @abstractmethod
    def tool_safety(self, tool: str) -> str | None:
        """The safety operation (an entry of the target's ``safety.allow``) that the debugger's
        tool ``tool`` needs, e.g. ``debug.write_memory``; ``None`` if it needs none. Raises
        ``NotSupported`` for a tool the session keeps to itself, ``InvalidArgument`` for one it
        doesn't know."""

    @abstractmethod
    def call(self, tool: str, args: dict[str, Any]) -> ToolResult:
        """Run one of the debugger's own tools in this session; check ``tool_safety`` first."""

    @abstractmethod
    def close(self) -> None:
        """Detach: remove what the session set and leave the core running."""


class Debugger(ABC):
    @abstractmethod
    def attach(self, server: GdbServer, workdir: Path, *, allowed: Collection[str] = ()) -> DebugSession:
        """Connect to ``server`` and halt the core. ``workdir`` holds the session's files (the
        debugger's configuration and log). ``allowed``: the target's ``safety.allow``; what
        writes memory or flash stays off in the debugger unless it is there."""
