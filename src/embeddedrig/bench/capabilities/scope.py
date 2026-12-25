"""Oscilloscope interface."""

from __future__ import annotations

from abc import ABC, abstractmethod


class Oscilloscope(ABC):
    @abstractmethod
    def measure(self, channel: int, quantity: str) -> float:
        """Measure e.g. ``frequency``, ``vpp``, ``vrms``, ``rise_time``, ``duty``."""

    @abstractmethod
    def screenshot(self) -> bytes:
        """Return a PNG of the screen."""
