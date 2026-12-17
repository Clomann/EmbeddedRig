"""Resetter interface."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Literal

ResetKind = Literal["hard", "soft", "halt"]


class Resetter(ABC):
    @abstractmethod
    def reset(self, kind: ResetKind = "hard") -> None:
        """Reset the target. ``halt`` leaves the core halted after reset."""
