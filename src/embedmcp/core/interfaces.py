"""An opened device interface: its transport and the protocol bound to it."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass
class DeviceInterface:
    name: str
    transport: Any
    protocol: Any

    def close(self) -> None:
        close = getattr(self.protocol, "close", None)
        try:
            if close is not None:
                close()
        finally:
            self.transport.close()
