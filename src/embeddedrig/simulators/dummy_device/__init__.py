"""Dummy device simulator: a stand-in DUT for end-to-end and regression tests.

Wire interfaces (no embeddedrig imports, so it behaves like a separate device):

- console UART on a pty: boot log and a small shell (``console.py``)
- probe port on TCP: flash, erase, reset, halt (``probe.py``)
- fake ``probe-rs`` and ``openocd`` executables on top of the probe port (``fake_tools.py``)
- fake OpenOCD server: OpenOCD's Tcl RPC port, as a shared OpenOCD offers it (``openocd_server.py``)
- REST API on HTTP (``rest_server.py``)
- text-command test API with events on a second pty (``text_shell.py``)
- in-application update over REST, shaped like the CAN sniffer's (``iap.py``)

Run it with ``embeddedrig-dummy-device`` or use ``DummyDeviceSimulator`` in tests.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Self

from embeddedrig.simulators.dummy_device.console import ConsoleShell
from embeddedrig.simulators.dummy_device.device import DummyDevice
from embeddedrig.simulators.dummy_device.fake_tools import ToolError, install_fake_tools
from embeddedrig.simulators.dummy_device.image import build_image
from embeddedrig.simulators.dummy_device.openocd_server import OpenOcdServer
from embeddedrig.simulators.dummy_device.probe import ProbeServer
from embeddedrig.simulators.dummy_device.rest_server import RestServer
from embeddedrig.simulators.dummy_device.text_shell import TestApiShell

FACTORY_VERSION = "0.9.0"


class DummyDeviceSimulator:
    """Device, console and test API ptys, probe port, OpenOCD Tcl port and REST API. Starts
    with a factory image and boots it."""

    def __init__(
        self,
        *,
        probe_port: int = 0,
        openocd_port: int = 0,
        http_port: int = 0,
        fw_version: str = FACTORY_VERSION,
        boot_delay: float = 0.02,
    ) -> None:
        self.console = ConsoleShell()
        self.device = DummyDevice(self.console.write, boot_delay=boot_delay)
        self.console.device = self.device
        self.device.flash(build_image(fw_version))
        self.probe = ProbeServer(self.device, port=probe_port)
        self.openocd = OpenOcdServer(self._probe_request, port=openocd_port)
        self.api = TestApiShell()
        self.api.device = self.device
        self.rest = RestServer(self.device, port=http_port)

    def start(self) -> Self:
        self.console.port.start()
        self.probe.start()
        self.openocd.start()
        self.api.start()
        self.rest.start()
        self.device.reset("hard")
        return self

    def stop(self) -> None:
        self.device.halt()
        self.probe.close()
        self.openocd.close()
        self.rest.close()
        self.api.close()
        self.console.port.close()

    def env(self) -> dict[str, str]:
        """Environment variables the dummy bench profile reads."""
        return {
            "DUMMY_DEVICE_CONSOLE_PTY": self.console.port.path,
            "DUMMY_DEVICE_PROBE_PORT": str(self.probe.port),
            "DUMMY_DEVICE_OPENOCD_PORT": str(self.openocd.port),
            "DUMMY_DEVICE_API_PTY": self.api.port.path,
            "DUMMY_DEVICE_HTTP_PORT": str(self.rest.port),
        }

    def _probe_request(self, cmd: str, **args: Any) -> dict[str, Any]:
        reply = self.probe.dispatch({"cmd": cmd, **args})
        if not reply.get("ok"):
            raise ToolError(str(reply.get("error", "probe error")))
        return reply

    def install_fake_tools(self, directory: Path) -> Path:
        """Write fake ``probe-rs`` and ``openocd`` executables for this simulator into ``directory``."""
        return install_fake_tools(directory, self.probe.port)

    def __enter__(self) -> Self:
        return self.start()

    def __exit__(self, *exc: object) -> None:
        self.stop()
