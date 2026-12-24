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

    def get(self, key: Hashable) -> Any:
        """The session under ``key``, ``None`` if there is none."""
        return self._sessions.get(key)

    def matching(self, matches: Callable[[Hashable], bool]) -> list[Any]:
        """The sessions whose key ``matches``."""
        return [s for k, s in self._sessions.items() if matches(k)]

    def close_where(self, matches: Callable[[Hashable], bool]) -> list[str]:
        """Close the sessions whose key ``matches``, so the next use creates them again;
        return error messages instead of raising."""
        errors = []
        for key in [k for k in self._sessions if matches(k)]:
            close = getattr(self._sessions.pop(key), "close", None)
            try:
                if close is not None:
                    close()
            except Exception as exc:  # noqa: BLE001 - keep closing the others
                errors.append(f"{key}: {exc}")
        return errors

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
