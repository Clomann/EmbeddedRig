"""labgrid backend: bench drivers from `labgrid <https://labgrid.readthedocs.io>`_, used as a
library (decision 0008). No labgrid environment file, coordinator or exporter: the labgrid
objects are made from the bench profile.

- **console** on a ``serial_port`` resource: see ``console``.
- **power** on a ``power_switch`` resource, for network power switches and smart plugs: see
  ``power``.
"""

from __future__ import annotations

import importlib.util
from typing import Any

from embeddedrig.bench.backends.base import Backend
from embeddedrig.bench.backends.labgrid import console, power
from embeddedrig.core.errors import NotSupported
from embeddedrig.core.host import HostContext

_PARTS = {"serial_port": console.LabgridConsole, "power_switch": power.LabgridPowerSwitch}
_KINDS = {"console": console.LabgridConsole, "power": power.LabgridPowerSwitch}


def _part(config: dict[str, Any]) -> Any:
    return _PARTS[(config.get("resource") or {}).get("type", "serial_port")]


class LabgridBackend(Backend):
    PROVIDES = frozenset({"console", "power"})
    RESOURCE_TYPES = frozenset(_PARTS)
    HOSTS = frozenset({"linux", "darwin"})  # labgrid needs fcntl
    PRIORITY = 110  # ``auto`` prefers serial_console until the migration is done
    SETTINGS = frozenset({"baud", "buffer", "model", "host", "index", "timeout"})
    RESOURCE_SETTINGS = frozenset({"path", "match", "model", "host", "index", "timeout"})

    def __init__(self, config: dict[str, Any], ctx: HostContext) -> None:
        super().__init__(config, ctx)
        self._part = _part(config)(config)

    @classmethod
    def check_available(cls, ctx: HostContext, config: dict[str, Any]) -> str | None:
        if importlib.util.find_spec("labgrid") is None:
            return "labgrid is not installed (pip install embeddedrig[labgrid])"
        if config.get("resource") is None:
            return None  # nothing to check before a resource is known
        return _part(config).problem(config)

    @classmethod
    def check_present(cls, ctx: HostContext, config: dict[str, Any]) -> str | None:
        return cls.check_available(ctx, config) or _part(config).absent(config)

    def capability(self, kind: str) -> Any:
        if not isinstance(self._part, _KINDS.get(kind, ())):
            raise NotSupported(f"the labgrid backend offers no '{kind}' on this resource")
        return self._part

    def close(self) -> None:
        self._part.close()
