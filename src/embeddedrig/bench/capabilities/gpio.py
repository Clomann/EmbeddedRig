"""Gpio interface: single lines the bench drives or reads, e.g. a boot pin, a button, a ready output."""

from __future__ import annotations

from abc import ABC, abstractmethod


class Gpio(ABC):
    """``line`` is the adapter's own name for a line, as the target's wiring gives it."""

    @abstractmethod
    def drive(self, line: str, high: bool) -> None:
        """Drive the line high or low until it is released."""

    @abstractmethod
    def release(self, line: str) -> bool:
        """Stop driving the line; ``False`` when the adapter can't, so it keeps its level."""

    @abstractmethod
    def read(self, line: str) -> bool | None:
        """Whether the line is high; ``None`` when the adapter can't tell."""
