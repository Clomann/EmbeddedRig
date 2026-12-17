"""PowerSwitch and PowerSupply interfaces."""

from __future__ import annotations

from abc import ABC, abstractmethod


class PowerSwitch(ABC):
    @abstractmethod
    def set(self, on: bool) -> None: ...

    @abstractmethod
    def state(self) -> bool: ...

    def cycle(self, off_time_s: float = 1.0) -> None:
        import time

        self.set(False)
        time.sleep(off_time_s)
        self.set(True)


class PowerSupply(ABC):
    @abstractmethod
    def set_output(self, on: bool) -> None: ...

    @abstractmethod
    def set_voltage(self, volts: float) -> None: ...

    @abstractmethod
    def set_current_limit(self, amps: float) -> None: ...

    @abstractmethod
    def measure(self) -> tuple[float, float]:
        """Return (volts, amps)."""
