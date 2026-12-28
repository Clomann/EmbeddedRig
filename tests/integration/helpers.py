"""Shared test helpers: repo paths, raw pty access and a TCP proxy, independent of the code
under test."""

from __future__ import annotations

import os
import pathlib
import re
import select
import socket
import threading
import time
import tty

REPO_PROFILES = pathlib.Path(__file__).resolve().parents[2] / "profiles"


class Pty:
    """Minimal raw reader/writer for a pty, independent of the code under test."""

    def __init__(self, path: str) -> None:
        self.fd = os.open(path, os.O_RDWR | os.O_NOCTTY)
        tty.setraw(self.fd)
        self.buf = ""

    def expect(self, pattern: str, timeout: float = 2.0) -> re.Match:
        deadline = time.monotonic() + timeout
        while True:
            m = re.search(pattern, self.buf)
            if m:
                self.buf = self.buf[m.end() :]
                return m
            left = deadline - time.monotonic()
            if left <= 0:
                raise AssertionError(f"{pattern!r} not seen; got {self.buf[-300:]!r}")
            if select.select([self.fd], [], [], left)[0]:
                self.buf += os.read(self.fd, 4096).decode(errors="replace")

    def send(self, text: str) -> None:
        os.write(self.fd, text.encode())

    def close(self) -> None:
        os.close(self.fd)


class Proxy:
    """TCP proxy to a local port, standing in for a poor link: it cuts a connection once the
    client sent more than ``limit`` bytes on it, and waits ``delay_s`` per KiB the client sends.
    ``busy`` stands in for a device that serves a path to one client at a time (as Zephyr's
    HTTP server does): the first ``busy`` connections get ``409 Conflict`` without reaching it."""

    BUSY = b"HTTP/1.1 409 Conflict\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"

    def __init__(self, port: int, limit: int | None = None, delay_s: float = 0.0, busy: int = 0) -> None:
        self.target, self.limit, self.delay_s, self.busy = port, limit, delay_s, busy
        self.server = socket.create_server(("127.0.0.1", 0))
        self.port = self.server.getsockname()[1]
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self) -> None:
        while True:
            try:
                client, _ = self.server.accept()
            except OSError:
                return
            if self.busy > 0:
                self.busy -= 1
                client.recv(65536)
                client.sendall(self.BUSY)
                client.close()
                continue
            upstream = socket.create_connection(("127.0.0.1", self.target))
            threading.Thread(target=self._pump, args=(client, upstream, self.limit, self.delay_s), daemon=True).start()
            threading.Thread(target=self._pump, args=(upstream, client, None, 0.0), daemon=True).start()

    @staticmethod
    def _pump(src: socket.socket, dst: socket.socket, limit: int | None, delay_s: float) -> None:
        sent = 0
        try:
            while data := src.recv(1024):
                if limit is not None and sent + len(data) > limit:
                    dst.sendall(data[: limit - sent])
                    break
                dst.sendall(data)
                sent += len(data)
                time.sleep(delay_s)
        except OSError:
            pass
        for s in (src, dst):
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            s.close()

    def close(self) -> None:
        self.server.close()


class Cable:
    """Joins a new pty, reachable as ``link``, to the device's port ``path``, so that a test can unplug
    it: then the port fails for whoever has it open, and ``link`` is gone."""

    def __init__(self, path: str, link: pathlib.Path) -> None:
        self.link = link
        self._device = os.open(path, os.O_RDWR | os.O_NOCTTY)
        self._master, self._slave = os.openpty()
        tty.setraw(self._slave)
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        link.symlink_to(os.ttyname(self._slave))

    def _run(self) -> None:
        ends = {self._device: self._master, self._master: self._device}
        while not self._stop.is_set():
            for fd in select.select(list(ends), [], [], 0.02)[0]:
                os.write(ends[fd], os.read(fd, 4096))

    def unplug(self) -> None:
        if self._stop.is_set():
            return
        self._stop.set()
        self._thread.join(2)
        self.link.unlink()
        for fd in (self._master, self._slave, self._device):
            os.close(fd)
