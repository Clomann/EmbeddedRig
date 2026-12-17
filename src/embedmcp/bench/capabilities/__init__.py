"""Capability interfaces. Backends implement these.

``CAPABILITY_INTERFACES`` maps the capability kind used in target profiles to its interface.
"""

from embedmcp.bench.capabilities.build import BuildSystem
from embedmcp.bench.capabilities.console import Console
from embedmcp.bench.capabilities.debug import Debugger
from embedmcp.bench.capabilities.flash import Flasher
from embedmcp.bench.capabilities.gpio import Gpio
from embedmcp.bench.capabilities.logic import LogicAnalyzer
from embedmcp.bench.capabilities.power import PowerSupply, PowerSwitch
from embedmcp.bench.capabilities.reset import Resetter
from embedmcp.bench.capabilities.scope import Oscilloscope

CAPABILITY_INTERFACES: dict[str, type] = {
    "build": BuildSystem,
    "flash": Flasher,
    "reset": Resetter,
    "debug": Debugger,
    "console": Console,
    "logic": LogicAnalyzer,
    "scope": Oscilloscope,
    "power": PowerSwitch,
    "supply": PowerSupply,
    "gpio": Gpio,
}

__all__ = [
    "CAPABILITY_INTERFACES",
    "BuildSystem",
    "Console",
    "Debugger",
    "Flasher",
    "Gpio",
    "LogicAnalyzer",
    "Oscilloscope",
    "PowerSupply",
    "PowerSwitch",
    "Resetter",
]
