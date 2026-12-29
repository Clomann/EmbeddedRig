"""PowerSwitch interface."""

from __future__ import annotations

import time
from abc import ABC, abstractmethod


class PowerSwitch(ABC):
    """One switchable outlet: a relay, a port of a managed USB hub, a smart plug, a
    bench supply's output, a simulated machine. ``cycle`` switches off, waits and switches on; a backend may do that natively."""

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

    def measure(self) -> tuple[float, float] | None:
        """Volts and amps at the outlet now; ``None`` when the switch can't measure."""
        return None
