"""BuildSystem interface."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path


@dataclass(frozen=True)
class BuildReport:
    ok: bool
    artifacts: dict[str, Path] = field(default_factory=dict)  # e.g. {"elf": ..., "image_bin": ...}
    log: str = ""
    duration_s: float = 0.0


class BuildSystem(ABC):
    @abstractmethod
    def build(self, variant: str | None = None) -> BuildReport: ...

    def artifacts(self) -> dict[str, Path]:
        """Declared artifact paths (absolute), whether or not they exist yet."""
        return {}
