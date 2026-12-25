"""PowerSwitch and PowerSupply interfaces."""

from __future__ import annotations

import time
from abc import ABC, abstractmethod


class PowerSwitch(ABC):
    """One switchable outlet: a relay, a port of a managed USB hub, a smart plug, a simulated
    machine. ``cycle`` switches off, waits and switches on; a backend may do that natively."""

    @abstractmethod
    def set(self, on: bool) -> None:
        """Switch the outlet on or off."""

    @abstractmethod
    def state(self) -> bool | None:
        """Whether the outlet is on; ``None`` when the switch can't tell."""

    def cycle(self, off_time_s: float = 1.0) -> None:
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
