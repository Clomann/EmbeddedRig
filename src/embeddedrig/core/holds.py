"""Run another tool while this process holds a target's lease (``Lab.hold``)."""

from __future__ import annotations

import signal
import subprocess
import threading
from collections.abc import Sequence

from embeddedrig.core.errors import ToolFailed

_FORWARDED = tuple(getattr(signal, name) for name in ("SIGTERM", "SIGHUP") if hasattr(signal, name))


def run_attached(command: Sequence[str]) -> int:
    """Run ``command`` on this process's stdin, stdout and stderr and return its exit code.

    SIGTERM and SIGHUP are passed on to the command, so it ends before the lease is released.
    Ctrl-C reaches the command directly (same process group); this waits for it to exit."""
    try:
        proc = subprocess.Popen(list(command))
    except OSError as exc:
        raise ToolFailed(f"cannot run {command[0]}: {exc}") from exc
    previous = {}
    if threading.current_thread() is threading.main_thread():
        for sig in _FORWARDED:
            previous[sig] = signal.signal(sig, lambda s, _frame: proc.send_signal(s))
    try:
        while True:
            try:
                return proc.wait()
            except KeyboardInterrupt:
                continue
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)
