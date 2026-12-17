"""Gpio interface."""

from __future__ import annotations

from abc import ABC, abstractmethod


class Gpio(ABC):
    @abstractmethod
    def set(self, pin: str, value: bool) -> None: ...

    @abstractmethod
    def get(self, pin: str) -> bool: ...
