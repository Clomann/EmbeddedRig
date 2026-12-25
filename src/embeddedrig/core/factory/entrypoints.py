"""Discovers built-in and external plugins through Python entry points.

Group ``embeddedrig.<group>``, entry point name = implementation name, value = class.
"""

from __future__ import annotations

from importlib.metadata import entry_points
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from embeddedrig.core.factory.registry import Registry


def load_entry_points(registry: Registry) -> None:
    from embeddedrig.core.factory.registry import GROUPS

    for group in GROUPS:
        for ep in entry_points(group=f"embeddedrig.{group}"):
            try:
                registry.register(group, ep.name, ep.load())
            except Exception as exc:  # noqa: BLE001 - a broken plugin must not break the others
                registry.load_errors.append(f"{group}/{ep.name}: {type(exc).__name__}: {exc}")
