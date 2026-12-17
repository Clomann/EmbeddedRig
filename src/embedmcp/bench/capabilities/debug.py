"""Debugger interface."""

from __future__ import annotations

from abc import ABC, abstractmethod


class Debugger(ABC):
    @abstractmethod
    def halt(self) -> None: ...

    @abstractmethod
    def resume(self) -> None: ...

    @abstractmethod
    def read_memory(self, address: int, size: int) -> bytes: ...

    @abstractmethod
    def write_memory(self, address: int, data: bytes) -> None: ...

    @abstractmethod
    def read_registers(self) -> dict[str, int]: ...
