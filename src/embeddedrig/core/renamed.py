"""Names that changed on the way to 1.0 (decision 0016). Until then the old ones still work, and
whoever uses one is told the new one. With 1.0 this module goes away, and with it what calls it.
"""

from __future__ import annotations

from typing import Any

BACKENDS = {"serial_console": "serial-console"}
OPERATIONS = {"device_interfaces": "iface_list"}  # MCP tools and the core's operations
_TIMEOUT = {"timeout": "timeout_s"}
ARGUMENTS = {
    "console_expect": _TIMEOUT,
    "can_expect": _TIMEOUT,
    "device_call": _TIMEOUT,
    "device_wait": _TIMEOUT | {"interval": "interval_s"},
    "iface_receive": _TIMEOUT,
    "debug_wait": _TIMEOUT,
    "power": {"off_time": "off_time_s"},
}


def note(old: str, new: str) -> str:
    return f"'{old}' is called '{new}' now; the old name works until 1.0"


def operation(name: str) -> tuple[str, list[str]]:
    """The operation's name now, and what to tell a caller who used the old one."""
    new = OPERATIONS.get(name, name)
    return new, [note(name, new)] if new != name else []


def arguments(operation: str, given: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """The arguments of a call of the operation (its name now) with their names now, and the notes."""
    names = {old: new for old, new in ARGUMENTS.get(operation, {}).items() if old in given and new not in given}
    return {names.get(k, k): v for k, v in given.items()}, [note(old, new) for old, new in names.items()]


def update_target(data: dict[str, Any]) -> list[str]:
    """Put the new names into a target profile as read from its file; what was old in it."""
    notes: list[str] = []
    for kind, cap in _blocks(data.get("capabilities")):
        if cap.get("driver") in BACKENDS:
            notes.append(f"capabilities.{kind}.driver: {note(cap['driver'], BACKENDS[cap['driver']])}")
            cap["driver"] = BACKENDS[cap["driver"]]
        if isinstance(prefer := cap.get("prefer"), list):
            notes += [f"capabilities.{kind}.prefer: {note(p, BACKENDS[p])}" for p in prefer if p in BACKENDS]
            cap["prefer"] = [BACKENDS.get(p, p) if isinstance(p, str) else p for p in prefer]
    for suite, spec in _blocks(data.get("tests")):
        notes += _rename_key(spec, "timeout_s", "timeout", f"tests.{suite}")
    states = data.get("states")
    for state, steps in states.items() if isinstance(states, dict) else ():
        for step in steps if isinstance(steps, list) else ():
            if isinstance(step, dict) and isinstance(step.get("gpio.set"), dict):
                notes += _rename_key(step["gpio.set"], "pulse_s", "pulse", f"states.{state}: gpio.set")
    return notes


def _blocks(value: Any) -> list[tuple[str, dict[str, Any]]]:
    """The mappings in a block of a profile that isn't validated yet."""
    return [(k, v) for k, v in value.items() if isinstance(v, dict)] if isinstance(value, dict) else []


def _rename_key(block: dict[str, Any], old: str, new: str, where: str) -> list[str]:
    if old not in block or new in block:
        return []
    block[new] = block.pop(old)
    return [f"{where}: {note(old, new)}"]
