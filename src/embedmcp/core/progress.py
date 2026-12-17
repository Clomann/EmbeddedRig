"""Progress reports for long operations (build, flash, waiting on the console, states).

A front end passes a ``Progress`` callback; MCP turns it into progress notifications. Values
only increase, as MCP requires: with a ``total`` they stay below ``step + 1``, without one
they are the elapsed seconds.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager

Progress = Callable[[float, "float | None", "str | None"], None]

HEARTBEAT_S = 2.0


def report(progress: Progress | None, value: float, total: float | None, message: str) -> None:
    """Call ``progress``; a failing report never fails the operation."""
    if progress is None:
        return
    try:
        progress(value, total, message)
    except Exception:  # noqa: BLE001, S110 - progress is best effort
        pass


@contextmanager
def heartbeat(
    progress: Progress | None,
    message: str,
    *,
    step: int = 0,
    total: int | None = None,
    interval: float = HEARTBEAT_S,
) -> Iterator[None]:
    """Report ``message`` with the elapsed time every ``interval`` while the block runs."""
    if progress is None:
        yield
        return
    stop = threading.Event()
    start = time.monotonic()

    def beat() -> None:
        while not stop.wait(interval):
            elapsed = time.monotonic() - start
            value = step + elapsed / (elapsed + 30.0) if total is not None else elapsed
            report(progress, value, total, f"{message} ({elapsed:.0f} s)")

    thread = threading.Thread(target=beat, daemon=True, name="progress")
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join()
