"""Updater interface and fixed update phases.

Every update runs through the same phases; what each phase does is up to the implementation.
An updater reaches the device only through ``DeviceAccess``, which the core provides.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from embeddedrig.core.host import HostContext
from embeddedrig.device.transports.base import TransferProgress

PHASES = ("prepare", "upload", "verify", "activate", "reconnect", "check")

# progress(phase, fraction 0..1, message)
ProgressCallback = Callable[[str, float, str], None]


@dataclass(frozen=True)
class ImageInfo:
    path: Path
    size: int
    crc32: int
    version: str | None = None  # expected version after the update; None: not checked


@dataclass(frozen=True)
class UpdateReport:
    ok: bool
    old_version: str | None
    new_version: str | None
    phase_durations_s: dict[str, float] = field(default_factory=dict)
    failed_phase: str | None = None
    detail: str = ""
    expected_version: str | None = None  # given, or read from the image; None: not checked
    warnings: list[str] = field(default_factory=list)
    proven: bool = False  # the device named the new image itself, e.g. by its hash
    device_state: Any = None  # after a failure: the update state the device reports, if it does


class DeviceAccess(ABC):
    """The device as an updater sees it."""

    @abstractmethod
    def call(
        self,
        binding: dict[str, Any],
        args: dict[str, Any],
        timeout: float | None = None,
        *,
        progress: TransferProgress | None = None,
    ) -> Any:
        """Run a binding (as in the API profile) on the updater's interface."""

    @abstractmethod
    def operation(self, op: str, args: dict[str, Any] | None = None) -> Any:
        """Run a device API operation, checked against its schemas."""


class Updater(ABC):
    HOSTS = None
    REQUIRES_EXE: tuple[str, ...] = ()
    SETTINGS: frozenset[str] | None = None  # the keys it reads; ``None``: it doesn't say

    def __init__(self, config: dict[str, Any], ctx: HostContext) -> None:
        self.config = config
        self.ctx = ctx

    @classmethod
    def check_available(cls, ctx: HostContext, config: dict[str, Any]) -> str | None:
        return None

    @abstractmethod
    def update(
        self, image: ImageInfo, device: DeviceAccess, progress: ProgressCallback | None = None
    ) -> UpdateReport:
        """Run all phases; a failing phase ends the update with ``ok=False``."""

    @abstractmethod
    def status(self, device: DeviceAccess) -> dict[str, Any]:
        """The running version (``version``) and the update state the device reports."""

    def image_version(self, data: bytes) -> str | None:
        """The version an image names, if this updater can tell from its bytes."""
        return None
