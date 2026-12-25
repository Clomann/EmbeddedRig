"""What EmbeddedRig knows of embedded-debugger-mcp's tools: their names, which need the target's
safety, and how to read their answers.

Pinned to the submodule's commit (``third_party/embedded-debugger-mcp``, 3c32dbe). Its tools
answer in text for people, so the texts below are a contract: the tool definitions are in
``src/tools/debugger_tools/*.rs`` (texts) and ``src/tools/types.rs`` (arguments), the list of
tools in ``server.rs``. A text that no longer reads as expected fails with ``ToolFailed``
instead of a wrong value; ``embeddedrig.testing.fake_embedded_debugger_mcp`` writes the same
texts, and the ``renode`` test checks them against the real binary.

What is read, by tool:

- ``connect``: ``Session ID: session_...``
- ``get_status``: ``- PC: 0x........``, ``- SP: 0x........`` (0 while running), ``- State:
  Halted|Running``, ``- Halt reason: ...`` (``N/A``: none)
- ``halt``, ``step``: ``PC:``, ``SP:`` and ``State: Halted``; ``run``: ``Status: Running``
- ``set_breakpoint``, ``clear_breakpoint``: ``Breakpoint set successfully.`` (``cleared``) and
  ``Address: 0x........``, the address it took
- ``read_memory`` (``format: hex``): after ``Data:``, one line per 16 bytes, ``0x........: ``,
  then the bytes as ``XX `` with one more space after the eighth, padded to 49 characters, then
  ``| `` and the ASCII
- ``diagnose_fault``, ``unwind_exception``: JSON (``core``, ``scb_raw``, ``cfsr_flags``,
  ``hfsr_flags``; ``in_exception``, ``frames``, ``note``), hex values as ``0x........`` strings
- ``disconnect``: ``Warning: releasing the target failed: ...`` if it couldn't
"""

from __future__ import annotations

import json
import re
from typing import Any

from embeddedrig.core.errors import InvalidArgument, NotSupported, ToolFailed

SESSION = "session"  # the session's own: its connection
# Every tool of the fork (server.rs lists 24), by what ``call`` needs for it: SESSION (refused,
# the session owns the connection), None (reads and run control: nothing), or the entry of the
# target profile's ``safety.allow`` that a tool writing memory or flash needs.
TOOLS: dict[str, str | None] = {
    "list_probes": SESSION,
    "connect": SESSION,
    "disconnect": SESSION,
    "probe_info": None,
    "get_status": None,
    "halt": None,
    "run": None,
    "step": None,
    "reset": None,
    "read_memory": None,
    "set_breakpoint": None,
    "clear_breakpoint": None,
    "diagnose_fault": None,
    "unwind_exception": None,
    "rtt_attach": None,
    "rtt_detach": None,
    "rtt_read": None,
    "rtt_channels": None,
    "write_memory": "debug.write_memory",
    "rtt_write": "debug.rtt_write",
    "flash_erase": "debug.flash_erase",
    "flash_program": "debug.flash_program",
    "flash_verify": "debug.flash_verify",
    "run_firmware": "debug.run_firmware",  # flashes, resets and attaches RTT: the deploy helper
}
# The debugger's own safety switches (its config's security section), from the same entries
MEMORY_WRITE = "debug.write_memory"
FLASH_ERASE = "debug.flash_erase"

_HEX = r"0x([0-9A-F]{8})"
_DUMP_LINE = re.compile(r"0x([0-9A-F]{8}): (.{49})\| ")


def safety(tool: str) -> str | None:
    """The ``safety.allow`` entry ``tool`` needs (``None``: none); refuses the session's own."""
    if tool not in TOOLS:
        raise InvalidArgument(
            f"embedded-debugger-mcp has no tool '{tool}' (that EmbeddedRig knows)",
            available=sorted(t for t, need in TOOLS.items() if need != SESSION),
            hint="a tool the submodule added goes into TOOLS in bench/backends/embedded_debugger_mcp/tools.py",
        )
    need = TOOLS[tool]
    if need == SESSION:
        raise NotSupported(
            f"'{tool}' belongs to the debug session: EmbeddedRig connects and disconnects it",
            hint="debug_attach and debug_detach",
        )
    return need


def unreadable(tool: str, text: str, what: str) -> ToolFailed:
    head = "\n".join(text.strip().splitlines()[:8])
    return ToolFailed(
        f"embedded-debugger-mcp {tool}: its answer has no {what}",
        tool=tool, text=head,
        hint="its result texts changed: update bench/backends/embedded_debugger_mcp/tools.py and the fake",
    )


def _field(tool: str, text: str, pattern: str, what: str) -> str:
    m = re.search(pattern, text, re.MULTILINE)
    if m is None:
        raise unreadable(tool, text, what)
    return m.group(1)


def session_id(text: str) -> str:
    return _field("connect", text, r"^Session ID: (session_\S+)$", "session ID")


def status(text: str) -> dict[str, Any]:
    """State (``halted``, ``running``), PC and SP (``None`` while running), halt reason."""
    state = _field("get_status", text, r"^- State: (Halted|Running)$", "state").lower()
    pc = int(_field("get_status", text, rf"^- PC: {_HEX}$", "PC"), 16)
    sp = int(_field("get_status", text, rf"^- SP: {_HEX}$", "SP"), 16)
    reason = _field("get_status", text, r"^- Halt reason: (.*)$", "halt reason").strip()
    halted = state == "halted"
    return {"state": state, "pc": pc if halted else None, "sp": sp if halted else None,
            "halt_reason": None if reason == "N/A" else reason}


def halted(text: str, tool: str = "halt") -> dict[str, int]:
    """``halt`` and ``step``: the core halted, at PC with SP."""
    _field(tool, text, r"^(State: Halted)$", "'State: Halted'")
    return {"pc": int(_field(tool, text, rf"^PC: {_HEX}$", "PC"), 16),
            "sp": int(_field(tool, text, rf"^SP: {_HEX}$", "SP"), 16)}


def breakpoint(tool: str, text: str, address: int) -> None:
    """``set_breakpoint``, ``clear_breakpoint``: done, at ``address``."""
    done = "set" if tool == "set_breakpoint" else "cleared"
    _field(tool, text, rf"^(Breakpoint {done} successfully\.)$", f"'Breakpoint {done} successfully.'")
    if int(_field(tool, text, rf"^Address: {_HEX}$", "address"), 16) != address:
        raise unreadable(tool, text, f"address 0x{address:08X}")


def resumed(text: str) -> None:
    _field("run", text, r"^(Status: Running)$", "'Status: Running'")


def memory(text: str, address: int, size: int) -> bytes:
    """The bytes of a ``read_memory`` hex dump of ``size`` bytes at ``address``."""
    _, sep, dump = text.partition("\nData:\n")
    if not sep:
        raise unreadable("read_memory", text, "'Data:' section")
    data = bytearray()
    for line in dump.splitlines():
        m = _DUMP_LINE.match(line)
        if m is None or int(m.group(1), 16) != address + len(data):
            raise unreadable("read_memory", text, f"hex dump line for 0x{address + len(data):08X}")
        try:
            data += bytes.fromhex(m.group(2))
        except ValueError:
            raise unreadable("read_memory", text, "hex bytes") from None
    if len(data) != size:
        raise unreadable("read_memory", text, f"{size} bytes (it has {len(data)})")
    return bytes(data)


def report(tool: str, text: str) -> dict[str, Any]:
    """The JSON of ``diagnose_fault`` and ``unwind_exception``."""
    try:
        out = json.loads(text)
    except ValueError:
        raise unreadable(tool, text, "JSON") from None
    if not isinstance(out, dict):
        raise unreadable(tool, text, "JSON object")
    return out


def word(value: Any) -> int | None:
    """A ``0x........`` value of a JSON report (``None`` stays ``None``)."""
    if value is None:
        return None
    if not isinstance(value, str) or not re.fullmatch(_HEX, value):
        raise ToolFailed(f"embedded-debugger-mcp: {value!r} is not a hex word", hint="its JSON changed")
    return int(value, 16)


def evidence(text: str) -> dict[str, Any]:
    """``diagnose_fault``: core registers and fault status registers as ints (``None``: not
    read), and the set CFSR and HFSR bits by name."""
    out = report("diagnose_fault", text)
    try:
        core = {k: word(out["core"][k]) for k in ("pc", "sp", "lr")}
        scb = {k: word(v) for k, v in out["scb_raw"].items()}
        flags = list(out["cfsr_flags"]) + list(out["hfsr_flags"])
    except (KeyError, TypeError, AttributeError):
        raise unreadable("diagnose_fault", text, "core, scb_raw, cfsr_flags and hfsr_flags") from None
    return {"core": core, "scb": scb, "flags": flags, "note": out.get("note")}


def unwound(text: str) -> dict[str, Any]:
    """``unwind_exception``: whether the core is in an exception, and the frames (``role``,
    ``pc`` as an int, ``file``, ``line``)."""
    out = report("unwind_exception", text)
    try:
        frames = [{"role": f["role"], "pc": word(f["pc"]), "file": f.get("file"), "line": f.get("line")}
                  for f in out["frames"]]
        in_exception = out.get("in_exception")
    except (KeyError, TypeError):
        raise unreadable("unwind_exception", text, "frames with role and pc") from None
    return {"in_exception": in_exception, "frames": frames, "note": out.get("note")}


def detach_warning(text: str) -> str | None:
    m = re.search(r"^Warning: releasing the target failed: (.*)$", text, re.MULTILINE)
    if m is not None:
        return m.group(1)
    if "Debug session disconnected successfully" not in text:
        raise unreadable("disconnect", text, "'Debug session disconnected successfully'")
    return None


def parse(tool: str, text: str, args: dict[str, Any]) -> Any:
    """What ``call`` can read from a tool's answer; ``None`` for a tool or text it can't."""
    try:
        if tool == "get_status":
            return status(text)
        if tool in ("halt", "step"):
            return halted(text, tool)
        if tool == "read_memory" and args.get("format", "hex") == "hex":
            start = re.search(r"^Address: 0x([0-9A-F]+)$", text, re.MULTILINE)
            if start is None:
                return None
            return {"address": f"0x{int(start.group(1), 16):08X}",
                    "hex": memory(text, int(start.group(1), 16), int(args.get("size", 0))).hex()}
        if tool in ("diagnose_fault", "unwind_exception"):
            return report(tool, text)
    except ToolFailed:
        return None
    return None
