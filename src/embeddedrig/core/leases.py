"""Exclusive leases on targets and bench resources, across processes.

A lease is a set of OS file locks (one per key, e.g. ``target:dummy-device`` and
``resource:dummy/probe``) in a lease directory. The OS releases them when the holding process
exits, so a crashed MCP server or test run never leaves a target locked. Each lock file also
records who holds it, for the error message of the next caller.
"""

from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO, Any

from embeddedrig.core.errors import TargetBusy

try:
    import fcntl

    def _try_lock(f: IO[str]) -> bool:
        try:
            fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except BlockingIOError:
            return False

    def _unlock(f: IO[str]) -> None:
        fcntl.flock(f.fileno(), fcntl.LOCK_UN)

except ImportError:  # Windows
    import msvcrt

    def _try_lock(f: IO[str]) -> bool:
        try:
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            return True
        except OSError:
            return False

    def _unlock(f: IO[str]) -> None:
        f.seek(0)
        msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)


def default_state_dir() -> Path:
    return Path(os.environ.get("EMBEDDEDRIG_STATE_DIR") or Path.home() / ".cache" / "embeddedrig")


@dataclass
class Lease:
    keys: list[str]
    holder: str
    since: float
    extra: dict[str, Any] = field(default_factory=dict)  # what the holder does with it, for others to see
    _files: list[IO[str]] = field(default_factory=list, repr=False)

    def info(self) -> dict[str, Any]:
        return {"holder": self.holder, "pid": os.getpid(), "since": self.since, "keys": self.keys, **self.extra}

    def annotate(self, **extra: Any) -> None:
        """Add to what the lock files say about this lease (e.g. ``debug_mode``), so other
        processes see it in ``LeaseManager.holder``."""
        self.extra.update(extra)
        for f in self._files:
            f.seek(0)
            f.truncate()
            f.write(json.dumps(self.info()))
            f.flush()

    def release(self) -> None:
        for f in self._files:
            try:
                f.seek(0)
                f.truncate()
                _unlock(f)
            finally:
                f.close()
        self._files.clear()

    @property
    def active(self) -> bool:
        return bool(self._files)


class LeaseManager:
    def __init__(self, directory: Path) -> None:
        self.directory = Path(directory)

    def acquire(self, keys: list[str], holder: str) -> Lease:
        """Lock every key or none; raise ``TargetBusy`` naming the current holder."""
        self.directory.mkdir(parents=True, exist_ok=True)
        lease = Lease(list(keys), holder, time.time())
        for key in keys:
            f = open(self._path(key), "a+")  # noqa: SIM115 - kept open while the lease lasts
            if not _try_lock(f):
                f.close()
                other = self.holder(key) or {}
                lease.release()
                who = other.get("holder", "another process")
                raise TargetBusy(
                    f"{key} is leased by {who} (pid {other.get('pid', '?')}); "
                    "it must call target_release, or exit",
                    key=key,
                    holder=other,
                )
            f.seek(0)
            f.truncate()
            f.write(json.dumps(lease.info()))
            f.flush()
            lease._files.append(f)
        return lease

    def holder(self, key: str) -> dict[str, Any] | None:
        """Who holds ``key`` (this process included), or ``None`` if it is free."""
        path = self._path(key)
        if not path.exists():
            return None
        with open(path, "a+") as f:
            if _try_lock(f):
                _unlock(f)
                return None
            f.seek(0)
            try:
                return json.loads(f.read() or "{}")
            except ValueError:
                return {}

    def _path(self, key: str) -> Path:
        return self.directory / (re.sub(r"[^A-Za-z0-9._-]", "_", key) + ".lock")
