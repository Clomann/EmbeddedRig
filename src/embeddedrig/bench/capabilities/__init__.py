"""Capability interfaces. Backends implement these.

``CAPABILITY_INTERFACES`` maps the capability kind used in target profiles to its interface.
"""

from embeddedrig.bench.capabilities.build import BuildSystem
from embeddedrig.bench.capabilities.can import CanBus
from embeddedrig.bench.capabilities.console import Console
from embeddedrig.bench.capabilities.debug import Debugger
from embeddedrig.bench.capabilities.flash import Flasher
from embeddedrig.bench.capabilities.gpio import Gpio
from embeddedrig.bench.capabilities.logic import LogicAnalyzer
from embeddedrig.bench.capabilities.power import PowerSupply, PowerSwitch
from embeddedrig.bench.capabilities.reset import Resetter
from embeddedrig.bench.capabilities.scope import Oscilloscope

CAPABILITY_INTERFACES: dict[str, type] = {
    "build": BuildSystem,
    "flash": Flasher,
    "reset": Resetter,
    "debug": Debugger,
    "console": Console,
    "can": CanBus,
    "logic": LogicAnalyzer,
    "scope": Oscilloscope,
    "power": PowerSwitch,
    "supply": PowerSupply,
    "gpio": Gpio,
}

__all__ = [
    "CAPABILITY_INTERFACES",
    "BuildSystem",
    "CanBus",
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
