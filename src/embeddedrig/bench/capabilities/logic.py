"""LogicAnalyzer interface."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, TypedDict


class Trigger(TypedDict, total=False):
    """Start recording at an edge on ``channel``; ``pre_s`` keeps that much before it.
    Waiting longer than ``timeout_s`` for the edge raises ``OperationTimeout``."""

    channel: int
    edge: Literal["rising", "falling"]
    pre_s: float
    timeout_s: float


@dataclass(frozen=True)
class Capture:
    """Recorded digital levels, as CSV: a time column in seconds, then one 0/1 column per
    channel in the order of ``channels``. Each row gives the levels from its time on, so
    rows may be every sample or only the changes. The caller owns the file afterwards.

    Times run from ``start_s`` (negative before a trigger, which is at 0) for ``duration_s``.
    """

    path: Path
    channels: tuple[int, ...]
    sample_rate_hz: int
    duration_s: float
    start_s: float = 0.0


class LogicAnalyzer(ABC):
    @abstractmethod
    def capture(
        self,
        channels: list[int],
        duration_s: float,
        sample_rate_hz: int | None = None,
        trigger: Trigger | None = None,
    ) -> Capture:
        """Record ``channels`` for ``duration_s`` (after the trigger, if one is given)."""
