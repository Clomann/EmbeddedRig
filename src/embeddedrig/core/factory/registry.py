"""Registries for backends, transports, protocols, API providers and updaters.

Implementations declare their metadata as class attributes; the registry only reads them.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

GROUPS = ("backends", "transports", "protocols", "api_providers", "updaters")


@dataclass(frozen=True)
class Implementation:
    group: str
    name: str
    cls: type

    def _attr(self, attr: str, default: Any) -> Any:
        return getattr(self.cls, attr, default)

    @property
    def provides(self) -> frozenset[str]:
        return frozenset(self._attr("PROVIDES", ()))

    @property
    def hosts(self) -> frozenset[str] | None:
        hosts = self._attr("HOSTS", None)
        return None if hosts is None else frozenset(hosts)

    @property
    def requires_exe(self) -> tuple[str, ...]:
        return tuple(self._attr("REQUIRES_EXE", ()))

    @property
    def resource_types(self) -> frozenset[str] | None:
        types = self._attr("RESOURCE_TYPES", None)
        return None if types is None else frozenset(types)

    @property
    def settings(self) -> frozenset[str] | None:
        """The keys it reads from a target profile; ``None`` if it doesn't say."""
        return self._attr("SETTINGS", None)

    @property
    def resource_settings(self) -> frozenset[str] | None:
        """The keys it reads from a bench resource that names it as its backend."""
        return self._attr("RESOURCE_SETTINGS", None)

    @property
    def runs_on(self) -> bool:
        return bool(self._attr("RUNS_ON", False))

    @property
    def priority(self) -> int:
        return int(self._attr("PRIORITY", 100))

    def describe(self) -> dict[str, Any]:
        out: dict[str, Any] = {"name": self.name, "class": f"{self.cls.__module__}.{self.cls.__qualname__}"}
        if self.provides:
            out["provides"] = sorted(self.provides)
        if self.hosts is not None:
            out["hosts"] = sorted(self.hosts)
        if self.requires_exe:
            out["requires_exe"] = list(self.requires_exe)
        for attr in ("KIND", "REQUIRES_TRANSPORT"):
            if hasattr(self.cls, attr):
                out[attr.lower()] = getattr(self.cls, attr)
        return out


class Registry:
    def __init__(self) -> None:
        self._impls: dict[str, dict[str, Implementation]] = {g: {} for g in GROUPS}
        self.load_errors: list[str] = []

    @classmethod
    def from_entry_points(cls) -> Registry:
        from embeddedrig.core.factory.entrypoints import load_entry_points

        registry = cls()
        load_entry_points(registry)
        return registry

    def register(self, group: str, name: str, impl_cls: type) -> None:
        if group not in self._impls:
            raise ValueError(f"unknown group '{group}' (expected one of {', '.join(GROUPS)})")
        self._impls[group][name] = Implementation(group, name, impl_cls)

    def get(self, group: str, name: str) -> Implementation | None:
        return self._impls[group].get(name)

    def all(self, group: str) -> list[Implementation]:
        return sorted(self._impls[group].values(), key=lambda i: (i.priority, i.name))

    def providers_of(self, kind: str) -> list[Implementation]:
        """Backends providing capability ``kind``, in auto-selection order."""
        return [i for i in self.all("backends") if kind in i.provides]

    def describe(self) -> dict[str, Any]:
        out: dict[str, Any] = {g: [i.describe() for i in self.all(g)] for g in GROUPS}
        if self.load_errors:
            out["load_errors"] = list(self.load_errors)
        return out
