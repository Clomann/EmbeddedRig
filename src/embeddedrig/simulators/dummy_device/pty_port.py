"""A pseudo-terminal that clients open like a serial port (e.g. with pyserial).

The simulator owns the master side. Output nobody reads is dropped once the pty buffer is
full, like a UART without a listener, so the simulator never blocks on writes.
"""

from __future__ import annotations

import os
import select
import threading
import tty
from collections.abc import Callable


class PtyPort:
    def __init__(self, on_input: Callable[[bytes], None]) -> None:
        self._on_input = on_input
        self._master, self._slave = os.openpty()
        tty.setraw(self._slave)  # no echo or line editing by the line discipline
        os.set_blocking(self._master, False)
        self.path = os.ttyname(self._slave)
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._read_loop, daemon=True, name=f"pty {self.path}")

    def start(self) -> None:
        self._thread.start()

    def write(self, data: bytes) -> None:
        try:
            os.write(self._master, data)
        except (BlockingIOError, OSError):
            pass  # nobody is reading: drop, as a UART would

    def close(self) -> None:
        self._stop.set()
        if self._thread.is_alive():
            self._thread.join(timeout=1)
        for fd in (self._master, self._slave):
            try:
                os.close(fd)
            except OSError:
                pass

    def _read_loop(self) -> None:
        while not self._stop.is_set():
            try:
                ready, _, _ = select.select([self._master], [], [], 0.05)
                if not ready:
                    continue
                data = os.read(self._master, 4096)
            except BlockingIOError:
                continue
            except OSError:
                return
            if data:
                self._on_input(data)
