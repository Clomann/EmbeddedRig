"""Dummy device simulator: a stand-in DUT for end-to-end and regression tests.

Wire interfaces (no embedmcp imports, so it behaves like a separate device):

- console UART on a pty: boot log and a small shell (``console.py``)
- probe port on TCP: flash, erase, reset, halt (``probe.py``)
- fake ``probe-rs`` and ``openocd`` executables on top of the probe port (``fake_tools.py``)
- later: REST API with IAP update and a text-command test API (M2, M3)

Run it with ``embedmcp-dummy-device`` or use ``DummyDeviceSimulator`` in tests.
"""

from __future__ import annotations

from pathlib import Path
from typing import Self

from embedmcp.simulators.dummy_device.console import ConsoleShell
from embedmcp.simulators.dummy_device.device import DummyDevice
from embedmcp.simulators.dummy_device.fake_tools import install_fake_tools
from embedmcp.simulators.dummy_device.image import build_image
from embedmcp.simulators.dummy_device.probe import ProbeServer

FACTORY_VERSION = "0.9.0"


class DummyDeviceSimulator:
    """Device, console pty and probe port. Starts with a factory image and boots it."""

    def __init__(
        self,
        *,
        probe_port: int = 0,
        fw_version: str = FACTORY_VERSION,
        boot_delay: float = 0.02,
    ) -> None:
        self.console = ConsoleShell()
        self.device = DummyDevice(self.console.write, boot_delay=boot_delay)
        self.console.device = self.device
        self.device.flash(build_image(fw_version))
        self.probe = ProbeServer(self.device, port=probe_port)

    def start(self) -> Self:
        self.console.port.start()
        self.probe.start()
        self.device.reset("hard")
        return self

    def stop(self) -> None:
        self.device.halt()
        self.probe.close()
        self.console.port.close()

    def env(self) -> dict[str, str]:
        """Environment variables the dummy bench profile reads."""
        return {
            "DUMMY_DEVICE_CONSOLE_PTY": self.console.port.path,
            "DUMMY_DEVICE_PROBE_PORT": str(self.probe.port),
        }

    def install_fake_tools(self, directory: Path) -> Path:
        """Write fake ``probe-rs`` and ``openocd`` executables for this simulator into ``directory``."""
        return install_fake_tools(directory, self.probe.port)

    def __enter__(self) -> Self:
        return self.start()

    def __exit__(self, *exc: object) -> None:
        self.stop()
