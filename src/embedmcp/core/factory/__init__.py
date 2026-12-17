"""Factories and registries that choose concrete implementations."""

from embedmcp.core.factory.factory import Factory, Selection
from embedmcp.core.factory.registry import GROUPS, Implementation, Registry

__all__ = ["GROUPS", "Factory", "Implementation", "Registry", "Selection"]
