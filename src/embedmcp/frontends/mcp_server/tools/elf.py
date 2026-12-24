"""ELF tools that need no target: elf_symbolize, elf_size_report.

Each reads an ELF only: no lease, the target is not touched. The ELF is ``elf`` (a path, or a
build artifact name of ``target``), else the target's own (its profile's gdb block, ``core``
naming one of several, else its build's ``elf`` artifact).
"""

from __future__ import annotations

from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

from embedmcp.core.lab import Lab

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
