"""ELF tools that need no target: elf_symbolize, elf_size_report, fault_decode.

Each reads an ELF only: no lease, the target is not touched. The ELF is ``elf`` (a path, or a
build artifact name of ``target``), else the target's own (its profile's gdb block, ``core``
naming one of several, else its build's ``elf`` artifact).
"""

from __future__ import annotations

from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

from embeddedrig.core.lab import Lab

_READ_ONLY = ToolAnnotations(read_only_hint=True, idempotent_hint=True, open_world_hint=False)


def register(server: MCPServer, lab: Lab) -> None:
    @server.tool(annotations=_READ_ONLY)
    def elf_symbolize(
        addresses: list[str], target: str | None = None, core: str | None = None, elf: str | None = None
    ) -> dict[str, Any]:
        """Map addresses (hex, e.g. "0x08001234"; the Thumb bit may be set) to the function or
        object and offset, the source file and line, and the functions inlined there
        (``frames``, innermost first, like addr2line -f -i). The ELF: ``elf`` (a path or a
        build artifact name), else the target's (``core`` for one of several cores)."""
        return lab.elf_symbolize(addresses, target, core, elf).to_dict()

    @server.tool(annotations=_READ_ONLY)
    def elf_size_report(
        target: str | None = None,
        core: str | None = None,
        elf: str | None = None,
        top: int = 20,
        filter: str | None = None,
        memory: str | None = None,
    ) -> dict[str, Any]:
        """Flash and RAM use of a firmware ELF: bytes per memory region (with the board's
        sizes when a target is given, else Cortex-M's address map), text/data/bss as GNU size
        counts them, the sections, and the ``top`` largest functions and objects. ``filter``:
        a regex on symbol names; ``memory``: only symbols in that region (e.g. "ram"). The
        ELF as for elf_symbolize."""
        return lab.elf_size_report(target, core, elf, top, filter, memory).to_dict()

    @server.tool(annotations=_READ_ONLY)
    def fault_decode(
        text: str, target: str | None = None, core: str | None = None, elf: str | None = None
    ) -> dict[str, Any]:
        """Decode a Cortex-M (ARMv7-M, ARMv8-M) fault dump from a log, e.g. Zephyr's or lines
        such as "CFSR: 0x00008200", "PC: 0x08001234": which fault and why in plain words, the
        faulting address, and PC and LR (the caller) as function and source line when an ELF
        is known (as for elf_symbolize; without target or elf, no symbols). Pass one dump at a
        time."""
        return lab.fault_decode(text, target, core, elf).to_dict()
