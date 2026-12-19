"""Live state of one target in this process: its lease, open sessions and console cursors."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from embedmcp.core.leases import Lease, LeaseManager
from embedmcp.core.sessions import SessionPool
from embedmcp.core.target import Target


def lease_keys(target: Target) -> list[str]:
    """The target itself plus every bench resource its capabilities and interfaces use."""
    refs = [c.resource for c in target.profile.capabilities.values() if c.resource]
    refs += [i.resource for i in target.profile.interfaces.values() if i.resource]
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

    def close(self) -> list[str]:
        """Close every session, then release the lease; return close errors."""
        errors = self.sessions.close_all()
        self.lease.release()
        return errors

    def info(self) -> dict[str, Any]:
        return {**self.lease.info(), "held_here": True}
