"""Flasher interface: development programming through a debug probe."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class FlashReport:
    image: Path
    bytes_written: int
    verified: bool
    duration_s: float


class Flasher(ABC):
    @abstractmethod
    def flash(self, image: Path, *, erase: bool = False, verify: bool = True) -> FlashReport:
        """Program ``image`` into the target."""

    @abstractmethod
    def erase(self) -> None:
        """Erase the whole flash. Dangerous: callers gate it through core.safety."""
