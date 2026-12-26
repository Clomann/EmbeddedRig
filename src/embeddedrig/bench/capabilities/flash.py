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
    running: bool | None = None  # whether the target runs the image now; None: unknown
    detail: str = ""  # why it doesn't


class Flasher(ABC):
    @abstractmethod
    def flash(
        self, image: Path, *, erase: bool = False, verify: bool = True, base_address: int | None = None
    ) -> FlashReport:
        """Program ``image`` into the target, verify it if asked, then let the target run it.
        When programming fails the target is let go too, if that works.
        ``base_address``: where a raw binary goes, instead of the configured address."""

    @abstractmethod
    def erase(self) -> None:
        """Erase the whole flash. Dangerous: callers gate it through core.safety."""

    def matches(self, image: Path, *, base_address: int | None = None) -> bool | None:
        """Whether the target already holds ``image``; ``None`` if this flasher can't tell.

        ``ensure_image`` flashes only when this is not ``True``.
        """
        return None
