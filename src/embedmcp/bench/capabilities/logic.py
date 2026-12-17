"""LogicAnalyzer interface."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Capture:
    path: Path  # raw or exported capture data
    channels: tuple[int, ...]
    sample_rate_hz: int
    duration_s: float


class LogicAnalyzer(ABC):
    @abstractmethod
    def capture(
        self,
        channels: list[int],
        duration_s: float,
        sample_rate_hz: int | None = None,
        trigger: dict | None = None,
    ) -> Capture: ...
