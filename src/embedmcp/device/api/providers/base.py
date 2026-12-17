"""API provider interface: turns a declaration source into an ``ApiSpec``."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

from embedmcp.device.api.operations import ApiSpec


class ApiProvider(ABC):
    @abstractmethod
    def load(self, data: dict[str, Any], source: str) -> ApiSpec:
        """Build the spec from a parsed API profile (``source`` names it in error messages)."""
