"""Factories and registries that choose concrete implementations."""

from embeddedrig.core.factory.factory import Factory, Selection
from embeddedrig.core.factory.registry import GROUPS, Implementation, Registry

__all__ = ["GROUPS", "Factory", "Implementation", "Registry", "Selection"]
