"""A device interface on the console's serial port (decision 0014).

A port has one owner. If the console and an interface name the same one, the console opens it, and the
interface gets this transport: it receives every byte the console does, and sends through it.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable

from embeddedrig.bench.capabilities.console import StreamConsole
from embeddedrig.device.transports.base import StreamTransport

_QUIET_S = 0.1  # the line counts as quiet after this long without traffic
_SETTLE_S = 0.5  # a device that logs all the time is never quiet
_MAX_BYTES = 1_000_000  # kept for a protocol that reads only during its calls


class ConsoleTransport(StreamTransport):
    def __init__(self, console: StreamConsole) -> None:  # made by the core, not by the factory
        self._console = console
        self._data = bytearray()
        self._cond = threading.Condition()
        self._stop_listening: Callable[[], None] | None = None

    def open(self) -> None:
        """Start listening. Also called while the port is away: the console opens it again by itself."""
        if self._stop_listening is None:
            self._stop_listening = self._console.listen(self._on_data)

    def close(self) -> None:
        """Stop listening; the port stays open for the console."""
        if self._stop_listening is not None:
            self._stop_listening()
            self._stop_listening = None

    @property
    def is_open(self) -> bool:
        return self._stop_listening is not None and self._console.is_up

    def send(self, data: bytes) -> None:
        self._console.send_bytes(data)

    def receive(self, timeout: float) -> bytes:
        with self._cond:
            self._cond.wait_for(lambda: self._data, timeout)
            data = bytes(self._data)
            self._data.clear()
            return data

    def settle(self) -> None:
        deadline = time.monotonic() + _SETTLE_S
        while (left := _QUIET_S - self._console.quiet_s) > 0 and time.monotonic() < deadline:
            time.sleep(left)

    def _on_data(self, data: bytes) -> None:
        with self._cond:
            self._data += data
            del self._data[:-_MAX_BYTES]
            self._cond.notify_all()
