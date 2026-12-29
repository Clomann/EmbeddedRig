"""Debug tools: a debug session on a core (the ``debug`` capability) and the debug mode."""

from __future__ import annotations

from typing import Any, Literal

import anyio.to_thread
from mcp.server.mcpserver import Context, MCPServer
from mcp.types import InputRequiredResult, ToolAnnotations

from embeddedrig.core.lab import Lab
from embeddedrig.frontends.mcp_server.tools import _confirm

_READ = ToolAnnotations(read_only_hint=True, open_world_hint=False)
_ACT = ToolAnnotations(read_only_hint=False, open_world_hint=False)


def register(server: MCPServer, lab: Lab) -> None:
    @server.tool(annotations=ToolAnnotations(read_only_hint=False, idempotent_hint=True, open_world_hint=False))
    def debug_attach(target: str, core: str | None = None) -> dict[str, Any]:
        """Attach the debugger to the core's GDB server and halt the core; returns its status
        as debug_status. ``core`` names one of several (target_describe's gdb). The session
        stays across calls until debug_detach or the end of the lease; while it is attached,
        flash, reset and power on the target are refused."""
        return lab.debug_attach(target, core).to_dict()

    @server.tool(annotations=ToolAnnotations(read_only_hint=False, idempotent_hint=True, open_world_hint=False))
    def debug_detach(target: str, core: str | None = None) -> dict[str, Any]:
        """End the debug session: the debugger removes what it set and the core runs on."""
        return lab.debug_detach(target, core).to_dict()

    @server.tool(annotations=_READ)
    def debug_status(target: str, core: str | None = None) -> dict[str, Any]:
        """Halted or running; halted: PC, SP, LR, where the PC is (function, file, line, from
        the core's ELF) and why the core halted."""
        return lab.debug_status(target, core).to_dict()

    @server.tool(annotations=_ACT)
    def debug_halt(target: str, core: str | None = None) -> dict[str, Any]:
        """Halt the core; its status, as debug_status."""
        return lab.debug_halt(target, core).to_dict()

    @server.tool(annotations=_ACT)
    def debug_resume(target: str, core: str | None = None) -> dict[str, Any]:
        """Let the core run on."""
        return lab.debug_resume(target, core).to_dict()

    @server.tool(annotations=_ACT)
    def debug_step(target: str, core: str | None = None) -> dict[str, Any]:
        """Execute one instruction on the halted core; its status, as debug_status."""
        return lab.debug_step(target, core).to_dict()

    @server.tool(annotations=_ACT)
    def debug_breakpoint(
        target: str,
        at: str | None = None,
        action: Literal["set", "clear", "list"] = "set",
        core: str | None = None,
    ) -> dict[str, Any]:
        """Hardware breakpoints in the debug session (a few per core: 4 to 8 on a Cortex-M).
        set one at ``at``: an address (0x...) or a symbol of the core's ELF, FILE:SYMBOL for a
        static function several files have, SYMBOL+OFFSET; clear the one at ``at``, or all
        without it; list them. The core must be halted to set or clear one. Then debug_resume,
        make the target get there (a request, a command), and debug_wait for the hit.
        Detaching clears them."""
        return lab.debug_breakpoint(target, at, action, core).to_dict()

    @server.tool(annotations=_READ)
    def debug_wait(target: str, timeout_s: float = 10.0, core: str | None = None) -> dict[str, Any]:
        """Wait until the core halts (at a breakpoint), at most ``timeout_s`` seconds; its status,
        as debug_status. Fails with code timeout while it still runs."""
        return lab.debug_wait(target, timeout_s, core).to_dict()

    @server.tool(annotations=_READ)
    def debug_registers(target: str, core: str | None = None) -> dict[str, Any]:
        """The core registers the debugger reads (at least PC, SP, LR); halt the core first."""
        return lab.debug_registers(target, core).to_dict()

    @server.tool(annotations=_READ)
    def debug_read_memory(target: str, address: str, size: int, core: str | None = None) -> dict[str, Any]:
        """Read ``size`` bytes (at most 4096) at ``address`` (hex): as hex and text, and the
        symbol the address is in. elf_size_report with a filter finds a variable's address.
        Halt the core first on most GDB servers."""
        return lab.debug_read_memory(target, address, size, core).to_dict()

    @server.tool(annotations=_READ)
    def debug_fault(target: str, core: str | None = None) -> dict[str, Any]:
        """Read and decode a Cortex-M fault from the halted core, as fault_decode decodes a log:
        the fault status bits in words, the faulting PC and its caller from the exception
        frame, symbolized with the core's ELF."""
        return lab.debug_fault(target, core).to_dict()

    @server.tool(annotations=ToolAnnotations(destructive_hint=True, open_world_hint=False))
    async def debug_call(
        target: str,
        tool: str,
        ctx: Context,
        args: dict[str, Any] | None = None,
        core: str | None = None,
        confirm: bool = False,
    ) -> dict[str, Any]:
        """Run one of the debugger's own tools (embedded-debugger-mcp's, e.g. get_status,
        step, set_breakpoint) by name with its ``args``, in the attached session; its answer
        as ``text``, and ``parsed`` where EmbeddedRig reads it. The session owns the
        connection (connect, disconnect, list_probes are refused). Tools that write memory or
        flash need the target profile's safety and the user's agreement, asked here if the
        client supports it, else pass ``confirm`` once they agreed."""
        answered = _confirm.answer(ctx)

        def run(confirmed: bool) -> dict[str, Any]:
            return lab.debug_call(target, tool, args, core, confirmed).to_dict()

        result = await anyio.to_thread.run_sync(run, confirm or bool(answered))
        if answered is None and _confirm.needs_confirmation(result):
            asked = await _confirm.ask(ctx, result)
            if isinstance(asked, InputRequiredResult):
                return asked  # type: ignore[return-value]  # the client asks and calls again
            if asked:
                result = await anyio.to_thread.run_sync(run, True)
        return result

    @server.tool(annotations=_ACT)
    def debug_mode(target: str, mode: Literal["managed", "direct"]) -> dict[str, Any]:
        """``direct``: free the core's GDB servers for a debugger outside EmbeddedRig, such as
        an IDE's GDB. This session's debug sessions detach and it keeps the target's lease
        (without the idle timeout); flash, reset, power and the debug tools are refused until
        ``managed`` again or target_release. target_describe shows the mode."""
        return lab.debug_mode(target, mode).to_dict()
