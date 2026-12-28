"""Live state of one target in this process: its lease, open sessions and console cursors."""

from __future__ import annotations

import time
from collections.abc import Collection
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from embeddedrig.core.config.models import GdbSpec
from embeddedrig.core.leases import Lease, LeaseManager
from embeddedrig.core.sessions import SessionPool
from embeddedrig.core.target import Target


def used_resources(target: Target) -> list[str]:
    """Every bench resource the target's capabilities and interfaces use, those that lose power
    with it, those of its GDB servers, and the outlets of those powered on demand."""
    refs = [c.resource for c in target.profile.capabilities.values() if c.resource]
    refs += [r for c in target.profile.capabilities.values() for r in c.powers]
    refs += [i.resource for i in target.profile.interfaces.values() if i.resource]
    gdb = target.profile.gdb
    refs += [s.resource for s in ([gdb] if isinstance(gdb, GdbSpec) else list((gdb or {}).values()))]
    names = {target.resource(r)[0] for r in refs}
    powered = [res.power for n in names if (res := target.resource(n)[1]) is not None and res.power]
    names |= {switch for power in powered for switch in power.switches}
    return sorted(names)


def tool_hosts(target: Target) -> list[str]:
    """The hosts the target's tools run on. Several targets may use one at a time, so they aren't
    part of the lease."""
    return sorted({target.resource(c.runs_on)[0] for c in target.profile.capabilities.values() if c.runs_on})


def lease_keys(target: Target) -> list[str]:
    """The target itself plus every bench resource it uses."""
    return [f"target:{target.name}"] + [f"resource:{target.profile.bench}/{n}" for n in used_resources(target)]


@dataclass
class OnDemand:
    """An outlet this runtime switched on, or found on, and switches off (decisions 0007, 0015)."""

    resources: set[str]  # those that need it, of the ones used so far
    session: Any  # the outlet's backend session
    switch: Any  # its PowerSwitch
    idle_off: float | None  # the longest of the resources'
    last_used: float = field(default_factory=time.monotonic)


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
        self.can_mark = 0  # CAN frames after the last action that may trigger some
        self.can_expect_end = 0  # end of the last can_expect match
        self.can_read_end: int | None = None  # end of the last can_read
        self.state: str | None = None  # state reached by ensure_state, until the next action
        self.event_end: dict[str, int] = {}  # interface -> cursor after the last device_events
        self.raw_end: dict[str, int] = {}  # interface -> cursor after the last iface_receive
        self.debug_mode = "managed"  # or "direct": the GDB servers are another debugger's (core.debug)
        self.on_demand: dict[str, OnDemand] = {}  # outlet -> what needs it
        self.present: set[str] = set()  # resources powered on demand that are on and were there
        self.held_off: set[str] = set()  # outlets switched off by the ``power`` operation

    def close(self) -> list[str]:
        """Switch off what this runtime switched on, close every session, then release the
        lease; return close errors."""
        errors = [e for name in list(self.on_demand) for e in self.power_off(name)]
        errors += self.sessions.close_all()
        self.lease.release()
        return errors

    def used_on_demand(self, now: float | None = None) -> None:
        """An operation used the target: its resources powered on demand count as used now."""
        for entry in self.on_demand.values():
            entry.last_used = time.monotonic() if now is None else now

    def idle_on_demand(self, now: float) -> list[str]:
        """The outlets whose resources were not used for their ``idle_off``."""
        return [n for n, e in self.on_demand.items() if e.idle_off is not None and now - e.last_used >= e.idle_off]

    def power_off(self, name: str) -> list[str]:
        """Close the sessions on what needs the outlet ``name`` and switch it off; return errors."""
        entry = self.on_demand.pop(name)
        errors = self.close_sessions_on(entry.resources)
        self.present -= entry.resources
        if any((res := self.target.resource(n)[1]) and res.type != "logic_analyzer" for n in entry.resources):
            self.state = None  # the board may have been off with it; an analyzer only watches
        try:
            entry.switch.set(False)
        except Exception as exc:  # noqa: BLE001 - reported, the other outlets still go off
            errors.append(f"switching {name} off: {exc}")
        try:
            entry.session.close()
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{name}: {exc}")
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
        gdb = t.profile.gdb
        servers = {"-": gdb} if isinstance(gdb, GdbSpec) else {core or "-": s for core, s in (gdb or {}).items()}
        cores = {core for core, s in servers.items() if t.resource(s.resource)[0] in resources}
        ifaces = {n for n, i in t.profile.interfaces.items() if i.resource and t.resource(i.resource)[0] in resources}

        def on_them(key: Any) -> bool:
            kind, name = key
            if kind == "debug":
                return name in cores
            return name in ifaces if kind == "interface" else kind != "updater" and name in resources

        errors = self.sessions.close_where(on_them)
        for kind in kinds:
            self.opened.pop(kind, None)
        if "console" in kinds:
            self.console_mark, self.expect_end, self.read_end = 0, 0, None
        if "can" in kinds:
            self.can_mark, self.can_expect_end, self.can_read_end = 0, 0, None
        for iface in ifaces:
            self.event_end.pop(iface, None)
            self.raw_end.pop(iface, None)
        return errors

    def info(self) -> dict[str, Any]:
        now = time.monotonic()
        powered = {n: {"resources": sorted(e.resources), "idle_s": round(now - e.last_used, 1), "idle_off_s": e.idle_off}
                   for n, e in self.on_demand.items()}
        return {**self.lease.info(), "held_here": True, **({"powered_on_demand": powered} if powered else {})}
