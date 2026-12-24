"""Live state of one target in this process: its lease, open sessions and console cursors."""

from __future__ import annotations

from collections.abc import Collection
from pathlib import Path
from typing import Any

from embedmcp.core.config.models import GdbSpec
from embedmcp.core.leases import Lease, LeaseManager
from embedmcp.core.sessions import SessionPool
from embedmcp.core.target import Target


def lease_keys(target: Target) -> list[str]:
    """The target itself plus every bench resource its capabilities and interfaces use, those
    that lose power with it, and those of its GDB servers."""
    refs = [c.resource for c in target.profile.capabilities.values() if c.resource]
    refs += [r for c in target.profile.capabilities.values() for r in c.powers]
    refs += [i.resource for i in target.profile.interfaces.values() if i.resource]
    gdb = target.profile.gdb
    refs += [s.resource for s in ([gdb] if isinstance(gdb, GdbSpec) else list((gdb or {}).values()))]
    names = sorted({target.resource(r)[0] for r in refs})
    return [f"target:{target.name}"] + [f"resource:{target.profile.bench}/{n}" for n in names]


class TargetRuntime:
    def __init__(self, target: Target, leases: LeaseManager, holder: str) -> None:
        self.target = target
        self.lease: Lease = leases.acquire(lease_keys(target), holder)
        self.sessions = SessionPool()
        self.opened: dict[str, Any] = {}  # capability kind -> capability object, once used
        self.artifacts: dict[str, Path] = {}  # from the last successful build
        self.console_mark = 0  # output after the last action that triggers output
        self.expect_end = 0  # end of the last console_expect match
        self.read_end: int | None = None  # end of the last console_read
        self.state: str | None = None  # state reached by ensure_state, until the next action
        self.event_end: dict[str, int] = {}  # interface -> cursor after the last device_events
        self.raw_end: dict[str, int] = {}  # interface -> cursor after the last iface_receive
        self.debug_mode = "managed"  # or "direct": the GDB servers are another debugger's (core.debug)

    def close(self) -> list[str]:
        """Close every session, then release the lease; return close errors."""
        errors = self.sessions.close_all()
        self.lease.release()
        return errors

    def close_sessions_on(self, resources: Collection[str]) -> list[str]:
        """Close the capability and interface sessions on these bench resources (e.g. before
        their power goes), so the next operation opens them again, and forget the cursors
        into their buffers. Return close errors."""
        t = self.target
        caps = t.profile.capabilities
        kinds = []
        for kind, spec in caps.items():
            base = caps.get(spec.via) if spec.via else spec
            if base is not None and base.resource and t.resource(base.resource)[0] in resources:
                kinds.append(kind)
        ifaces = {n for n, i in t.profile.interfaces.items() if i.resource and t.resource(i.resource)[0] in resources}

        def on_them(key: Any) -> bool:
            kind, name = key
            return name in ifaces if kind == "interface" else kind != "updater" and name in resources

        errors = self.sessions.close_where(on_them)
        for kind in kinds:
            self.opened.pop(kind, None)
        if "console" in kinds:
            self.console_mark, self.expect_end, self.read_end = 0, 0, None
        for iface in ifaces:
            self.event_end.pop(iface, None)
            self.raw_end.pop(iface, None)
        return errors

    def info(self) -> dict[str, Any]:
        return {**self.lease.info(), "held_here": True}
