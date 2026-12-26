"""API provider interface: turns a declaration source into an ``ApiSpec``."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

from embeddedrig.device.api.operations import ApiSpec


class ApiProvider(ABC):
    def __init__(self, config: dict[str, Any] | None = None, ctx: Any = None) -> None:
        self.config = config or {}  # ``folder``: where the API profile is, for paths in it
        self.ctx = ctx

    @abstractmethod
    def load(self, data: dict[str, Any], source: str) -> ApiSpec:
        """Build the spec from a parsed API profile (``source`` names it in error messages)."""
