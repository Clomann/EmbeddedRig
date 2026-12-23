"""Records every operation on a target in one JSON-lines file per state directory.

Every process that uses the same state directory (MCP server, pytest run, CLI command) appends
to the same file, so the journal shows what happened on the bench, whoever did it. Readers pass
the cursor (a byte offset) they got last time, as with console output. Entries carry the call
and the outcome, not the bulky result data; ``core.journal_export`` turns them into pytest files.
"""

from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path
from typing import Any

MAX_BYTES = 4 * 1024 * 1024  # the file moves to journal.1.jsonl once it grows past this


class Journal:
    def __init__(self, path: Path, holder: str, max_bytes: int = MAX_BYTES) -> None:
        self.path = Path(path)
        self.holder = holder
        self.max_bytes = max_bytes
        self._lock = threading.Lock()

    def append(self, entry: dict[str, Any]) -> None:
        """Add an entry (stamped with time, holder and pid); raises ``OSError`` on failure."""
        record = {"time": round(time.time(), 3), "holder": self.holder, "pid": os.getpid(), **entry}
        line = (json.dumps(record, default=str, separators=(",", ":")) + "\n").encode()
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            try:
                if self.path.stat().st_size + len(line) > self.max_bytes:
                    os.replace(self.path, self.path.with_suffix(".1.jsonl"))
            except FileNotFoundError:
                pass
            # one write() on an O_APPEND file: lines of concurrent writers don't interleave
            fd = os.open(self.path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
            try:
                os.write(fd, line)
            finally:
                os.close(fd)

    def read(self, since: int | None = None, limit: int = 100) -> dict[str, Any]:
        """At most ``limit`` entries after cursor ``since``, oldest first; without ``since`` the
        last ``limit`` entries. ``end`` is the cursor to pass next time; ``reset`` says the file
        was rotated since that cursor, so reading started over."""
        limit = max(1, limit)
        try:
            raw = self.path.read_bytes()
        except FileNotFoundError:
            raw = b""
        reset = since is not None and since > len(raw)
        start = 0 if since is None or reset else since
        body = raw[start:]
        body = body[: body.rfind(b"\n") + 1]  # complete lines only; a writer may be mid-line
        lines = body.splitlines(keepends=True)
        if since is None:
            skipped = lines[:-limit]
            start += sum(len(x) for x in skipped)
            lines = lines[len(skipped) :]
        else:
            lines = lines[:limit]
        entries = []
        cursor = start
        for line in lines:
            cursor += len(line)
            try:
                entries.append({**json.loads(line), "cursor": cursor})
            except ValueError:
                continue
        return {"entries": entries, "start": start, "end": cursor, "reset": reset}
