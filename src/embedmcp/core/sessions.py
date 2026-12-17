"""One shared session per physical resource, reused across capabilities.

A probe can't be opened twice, so the backend instance for (backend, resource) is created once
and serves every capability it provides.
"""

from __future__ import annotations

from collections.abc import Callable, Hashable
from typing import Any


class SessionPool:
    def __init__(self) -> None:
        self._sessions: dict[Hashable, Any] = {}

    def get_or_create(self, key: Hashable, create: Callable[[], Any]) -> Any:
        if key not in self._sessions:
            self._sessions[key] = create()
        return self._sessions[key]

    def __contains__(self, key: Hashable) -> bool:
        return key in self._sessions

    def close_all(self) -> list[str]:
        """Close every session; return error messages instead of raising."""
        errors = []
        for key, session in list(self._sessions.items()):
            close = getattr(session, "close", None)
            try:
                if close is not None:
                    close()
            except Exception as exc:  # noqa: BLE001 - keep closing the others
                errors.append(f"{key}: {exc}")
        self._sessions.clear()
        return errors
