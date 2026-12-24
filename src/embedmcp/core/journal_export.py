"""Turns journal entries into a pytest file that replays them through the pytest plugin.

Each recorded operation on the target becomes one step of a single test, run through the
plugin's ``target`` fixture (``embedmcp.frontends.pytest_plugin``), with the recorded summary as
a comment. A step that succeeded must succeed again; a step that failed with a code the device
or the firmware caused (e.g. ``update_failed``, ``expect_mismatch``) must fail again with that
code. Results are not compared: the journal doesn't keep them. Operations that check something
(``console_expect``, ``device_call`` with its schema, ``device_update`` with its version check)
assert by themselves.

Left out, each with its reason: failures of the bench or of the call itself (busy target,
missing resource, bad argument, ...), operations that don't belong in a replay (``hold`` runs
another tool, ``test_run`` runs a suite, ``acquire`` and ``release`` are the fixture's job).
Recorded cursors (``since``) are dropped: they belong to the recording session.
"""

from __future__ import annotations

import inspect
import json
import time
from collections.abc import Callable, Iterable
from typing import Any

# Failures that say something about the bench or the call, not about the device.
NOT_DEVICE_RESULTS = frozenset(
    {
        "config_error",
        "unknown_target",
        "invalid_argument",
        "not_supported",
        "no_driver_available",
        "target_busy",
        "resource_unavailable",
        "tool_failed",
        "safety_refused",
        "error",
    }
)
NOT_REPLAYED = {
    "hold": "runs another tool",
    "test_run": "runs a whole suite",
    "acquire": "the target fixture holds the lease",
    "release": "the target fixture holds the lease",
}
DROPPED_ARGS = frozenset({"since"})


def to_pytest(
    entries: Iterable[dict[str, Any]],
    target: str,
    signature_of: Callable[[str], inspect.Signature | None],
) -> tuple[str, int, list[dict[str, Any]]]:
    """Return the pytest source, the number of steps and the skipped entries (op, reason).

    ``signature_of(op)`` gives the core operation's signature, so arguments left at their
    default are not written out."""
    steps: list[str] = []
    skipped: list[dict[str, Any]] = []
    first = last = None
    holders: list[str] = []
    for entry in entries:
        op = entry.get("op", "")
        reason = _skip_reason(entry, signature_of)
        if reason:
            skipped.append({"op": op, "time": entry.get("time"), "reason": reason})
            continue
        first = first if first is not None else entry.get("time")
        last = entry.get("time")
        if entry.get("holder") not in holders:
            holders.append(entry.get("holder"))
        args = _explicit_args(op, entry.get("args") or {}, signature_of(op))
        steps.append(_step(entry, op, args, target))
    return _module(target, steps, holders, first, last), len(steps), skipped


def _skip_reason(entry: dict[str, Any], signature_of: Callable[[str], inspect.Signature | None]) -> str | None:
    op = entry.get("op", "")
    if op in NOT_REPLAYED:
        return NOT_REPLAYED[op]
    if signature_of(op) is None:
        return "not an operation of this version"
    if not entry.get("ok") and entry.get("error") in NOT_DEVICE_RESULTS:
        return f"failed on the bench or the call ({entry.get('error')}), not a device result"
    return None


def _explicit_args(op: str, args: dict[str, Any], signature: inspect.Signature | None) -> dict[str, Any]:
    params = signature.parameters if signature else {}
    out = {}
    for key, value in args.items():
        if key in DROPPED_ARGS:
            continue
        param = params.get(key)
        if param is not None and param.default is not inspect.Parameter.empty and param.default == value:
            continue
        out[key] = value
    return out


def _step(entry: dict[str, Any], op: str, args: dict[str, Any], target: str) -> str:
    call = _call(op, args)
    summary = str(entry.get("summary", "")).removeprefix(f"{target}: ")
    comment = f"    # {_clock(entry.get('time'))} {op}: {_one_line(summary)}"
    if entry.get("ok"):
        return f"{comment}\n    {call}\n"
    return (
        f"{comment}\n"
        f"    with pytest.raises(OperationFailed) as failed:\n"
        f"        {call}\n"
        f"    assert failed.value.code == {_literal(entry.get('error'))}\n"
    )


def _call(op: str, args: dict[str, Any]) -> str:
    """The plugin's method where it has one, else ``target.run``."""
    a = dict(args)
    if op == "device_call":
        api_args = a.pop("args", None) or {}
        head = [_literal(a.pop("op"))]
        return f"target.call({_join(head, a, api_args)})"
    if op == "flash" and not a.get("erase"):
        a.pop("erase", None)
        return f"target.flash({_join(_positional(a, 'image'), a)})"
    if op == "reset":
        return f"target.reset({_join(_positional(a, 'kind'), a)})"
    if op == "power":
        return f"target.power({_join(_positional(a, 'action'), a)})"
    if op == "device_update":
        return f"target.update({_join(_positional(a, 'image'), a)})"
    if op == "ensure_state":
        return f"target.ensure_state({_join(_positional(a, 'state'), a)})"
    if op == "image_info":
        return f"target.image_info({_join(_positional(a, 'image'), a)})"
    if op == "update_status":
        return "target.update_status()"
    return f"target.run({_join([_literal(op)], a)})"


def _positional(args: dict[str, Any], key: str) -> list[str]:
    return [_literal(args.pop(key))] if key in args else []


def _join(positional: list[str], *keywords: dict[str, Any]) -> str:
    parts = list(positional)
    for kw in keywords:
        for key, value in kw.items():
            parts.append(f"{key}={_literal(value)}" if key.isidentifier() else f"**{{{key!r}: {_literal(value)}}}")
    return ", ".join(parts)


def _literal(value: Any) -> str:
    """Python source for a JSON value; strings with backslashes as raw strings when possible."""
    if isinstance(value, str):
        if "\\" in value and '"' not in value and not value.endswith("\\") and "\n" not in value:
            return f'r"{value}"'
        return json.dumps(value, ensure_ascii=False)  # a valid Python string literal too
    return repr(value)


def _module(target: str, steps: list[str], holders: list[str], first: float | None, last: float | None) -> str:
    when = f"{_stamp(first)} to {_stamp(last)}" if first is not None else "nothing to replay"
    body = "\n".join(steps) if steps else "    pass  # no operation to replay\n"
    imports = (
        "\nimport pytest\n\nfrom embedmcp.frontends.pytest_plugin import OperationFailed\n"
        if any("pytest.raises" in step for step in steps) else ""
    )
    return (
        f'"""Replay of operations on {target}, exported from the EmbeddedMCP journal.\n'
        f"\n"
        f"Recorded {when} by {', '.join(str(h) for h in holders) or 'nobody'}. Each step must succeed,\n"
        f"or fail with the recorded code, again; results are not compared. Image paths are the\n"
        f"recorded ones: use the image and baseline_image fixtures to make them options.\n"
        f"\n"
        f"    pytest THIS_FILE --embedmcp-target {target} --embedmcp-profiles PROFILES\n"
        f'"""\n'
        f"\n"
        f"from __future__ import annotations\n"
        f"{imports}"
        f"\n"
        f"\n"
        f"def test_recorded_operations(target):\n"
        f"{body}"
    )


def _clock(t: float | None) -> str:
    return time.strftime("%H:%M:%S", time.localtime(t)) if t is not None else "--:--:--"


def _stamp(t: float | None) -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(t)) if t is not None else "?"


def _one_line(text: str, limit: int = 90) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[: limit - 3] + "..."
