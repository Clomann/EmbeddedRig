"""Shared test helpers: repo paths and raw pty access independent of the code under test."""

from __future__ import annotations

import os
import pathlib
import re
import select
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
