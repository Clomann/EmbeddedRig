"""Resolves an operation to an interface binding (via: / default)."""

from __future__ import annotations

from typing import Any

from embeddedrig.core.errors import NotSupported
from embeddedrig.device.api.operations import Operation


def resolve_binding(
    op: Operation, via: str | None = None, default: str | None = None
) -> tuple[str, dict[str, Any]]:
    """Pick the interface for ``op``.

    ``via`` must be bound if given. Otherwise the target's default interface is used if the
    operation is bound there, else the operation's only binding.
    """
    available = sorted(op.bindings)
    if via is not None:
        if via not in op.bindings:
            raise NotSupported(
                f"operation '{op.name}' has no binding for interface '{via}'", available=available
            )
        return via, op.bindings[via]
    if default is not None and default in op.bindings:
        return default, op.bindings[default]
    if len(op.bindings) == 1:
        (name, binding), = op.bindings.items()
        return name, binding
    raise NotSupported(
        f"operation '{op.name}' needs an explicit interface (via)", available=available
    )
