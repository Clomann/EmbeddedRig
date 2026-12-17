"""Updater interface and fixed update phases.

Every update runs through the same phases; what each phase does is up to the implementation.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from embedmcp.core.host import HostContext

PHASES = ("prepare", "upload", "verify", "activate", "reconnect", "check")

# progress(phase, fraction 0..1, message)
ProgressCallback = Callable[[str, float, str], None]


@dataclass(frozen=True)
class ImageInfo:
    path: Path
    size: int
    crc32: int
    version: str | None = None


@dataclass(frozen=True)
class UpdateReport:
    ok: bool
    old_version: str | None
    new_version: str | None
    phase_durations_s: dict[str, float] = field(default_factory=dict)
    failed_phase: str | None = None
    detail: str = ""


class Updater(ABC):
    HOSTS = None
    REQUIRES_EXE: tuple[str, ...] = ()

    def __init__(self, config: dict[str, Any], ctx: HostContext) -> None:
        self.config = config
        self.ctx = ctx

    @classmethod
    def check_available(cls, ctx: HostContext, config: dict[str, Any]) -> str | None:
        return None

    @abstractmethod
    def update(self, image: ImageInfo, device: Any, progress: ProgressCallback | None = None) -> UpdateReport:
        """Run all phases. ``device`` gives access to interfaces and API operations."""
