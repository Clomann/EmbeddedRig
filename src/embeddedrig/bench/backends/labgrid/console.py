"""Console through labgrid's ``SerialDriver``, with the same parameters as the ``serial-console``
backend: a device path (or USB ``match``), ``socket://host:port`` or ``rfc2217://host:port``.

labgrid isn't thread-safe: every public driver method puts itself on one stack per process
(``labgrid.step``). Here a console has a reader thread and operations run in worker threads, so
each such call holds ``LOCK``, and none may wait for the device while it does.
"""

from __future__ import annotations

import select
import threading
from typing import Any
from urllib.parse import urlsplit

from embeddedrig.bench.backends.buffered_console import DEFAULT_BUFFER, BufferedConsole
from embeddedrig.core.errors import ResourceUnavailable
from embeddedrig.core.host import find_serial_port

LOCK = threading.Lock()  # held for each call of a labgrid driver's public methods
_WAIT_S = 0.05  # for output, without LOCK; then the reader looks whether to stop
_POLL_S = 0.01
_CHUNK = 4096
_NETWORK = {"socket": "raw", "rfc2217": "rfc2217"}  # URL scheme to NetworkSerialPort's protocol


class LabgridConsole(BufferedConsole):
    def __init__(self, config: dict[str, Any]) -> None:
        path, reason = find_serial_port(config.get("resource") or {})
        reason = reason or _unsupported(path)
        if reason:
            raise ResourceUnavailable(f"console port unavailable: {reason}")
        import serial

        with LOCK:  # two consoles may import it at the same time
            from labgrid import Target
            from labgrid.driver import SerialDriver
            from labgrid.resource import NetworkSerialPort, RawSerialPort

        self._target = Target(f"console {path}")
        baud = int(config.get("baud", 115200))
        url = urlsplit(path)
        if url.scheme in _NETWORK:
            NetworkSerialPort(self._target, None, host=url.hostname, port=url.port, speed=baud,
                              protocol=_NETWORK[url.scheme])
        else:
            RawSerialPort(self._target, None, port=path, speed=baud)
        self._pollable = url.scheme != "rfc2217"  # pyserial reads that one in a thread of its own
        self._driver = SerialDriver(self._target, None)
        if url.scheme not in _NETWORK:
            self._driver.serial.exclusive = True  # labgrid leaves that to its coordinator
        if self._pollable:  # rfc2217 has no write timeout
            self._driver.serial.write_timeout = 5  # a write must not hold LOCK for ever
        try:
            self._target.activate(self._driver)
        except (serial.SerialException, OSError, ValueError) as exc:
            self._target.cleanup()
            raise ResourceUnavailable(f"cannot open {path}: {exc}") from exc
        self._resource = config["resource"]
        self.CAN_REOPEN = url.scheme not in _NETWORK
        self._start(path, int(config.get("buffer", DEFAULT_BUFFER)))

    @staticmethod
    def problem(config: dict[str, Any]) -> str | None:
        path, reason = find_serial_port(config["resource"])
        return reason or _unsupported(path)

    @staticmethod
    def absent(config: dict[str, Any]) -> str | None:
        return None  # ``problem`` looked for the port already

    # -- the port, for BufferedConsole --------------------------------------------------
    def _receive(self) -> bytes:
        from pexpect import TIMEOUT

        if self._pollable and not select.select([self._driver.serial], [], [], _WAIT_S)[0]:
            return b""
        try:
            with LOCK:
                return self._driver.read(size=_CHUNK, timeout=0.0)  # returns at once
        except TIMEOUT:
            if not self._pollable:
                self._stop.wait(_POLL_S)
            return b""

    def _transmit(self, data: bytes) -> None:
        try:
            with LOCK:
                self._driver.write(data)
        except OSError as exc:  # pyserial's SerialException is one
            raise ResourceUnavailable(f"console {self.path} failed: {exc}") from exc

    def _reopen(self) -> bool:
        path, _ = find_serial_port(self._resource)  # a USB match may have moved
        try:
            with LOCK:
                self._driver.close()
                if path is None:
                    return False
                self._driver.serial.port = path
                self._driver.open()
        except Exception:  # noqa: BLE001 - not ready yet, also a termios.error; the reader tries again
            return False
        return True

    def _close_port(self) -> None:
        self._target.cleanup()


def _unsupported(path: str | None) -> str | None:
    if path is None or "://" not in path:
        return None
    url = urlsplit(path)
    if url.scheme not in _NETWORK:
        return f"labgrid opens no {url.scheme}:// ports, only {', '.join(f'{s}://' for s in _NETWORK)} and devices"
    if not url.hostname or not url.port:
        return f"{path} needs a host and a port"
    return None
