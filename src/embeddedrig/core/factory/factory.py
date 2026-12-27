"""Selects an implementation by config, host OS and availability; explains rejections."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from embeddedrig.core.errors import NoDriverAvailable, Rejection
from embeddedrig.core.factory.registry import Implementation, Registry
from embeddedrig.core.host import HostContext


@dataclass(frozen=True)
class Selection:
    implementation: Implementation | None
    rejections: list[Rejection] = field(default_factory=list)
    source: str = "auto"  # "explicit" | "prefer" | "auto"

    @property
    def ok(self) -> bool:
        return self.implementation is not None

    def describe(self) -> dict[str, Any]:
        return {
            "selected": self.implementation.name if self.implementation else None,
            "source": self.source,
            "rejected": [r.to_dict() for r in self.rejections],
        }


class Factory:
    def __init__(self, registry: Registry, ctx: HostContext) -> None:
        self.registry = registry
        self.ctx = ctx

    def select(
        self,
        group: str,
        *,
        kind: str | None = None,
        driver: str | None = None,
        prefer: Sequence[str] = (),
        config: dict[str, Any] | None = None,
        resource_type: str | None = None,
    ) -> Selection:
        """Choose an implementation without instantiating it.

        ``driver`` names one explicitly; ``driver: auto`` (or none) tries ``prefer`` in order,
        else every registered candidate (for backends: those providing ``kind``).
        """
        if driver and driver != "auto":
            candidates, source = [driver], "explicit"
        elif prefer:
            candidates, source = list(prefer), "prefer"
        else:
            impls = self.registry.providers_of(kind) if group == "backends" and kind else self.registry.all(group)
            candidates, source = [i.name for i in impls], "auto"

        rejections: list[Rejection] = []
        for name in candidates:
            reason = self._reject_reason(group, name, kind, config or {}, resource_type)
            if reason is None:
                return Selection(self.registry.get(group, name), rejections, source)
            rejections.append(Rejection(name, reason))
        if not candidates:
            rejections.append(Rejection("*", f"no implementation of '{kind or group}' is installed"))
        return Selection(None, rejections, source)

    def create(self, group: str, *, config: dict[str, Any] | None = None, **select_args: Any) -> Any:
        """Select and instantiate; raise ``NoDriverAvailable`` with all reasons if none fits."""
        selection = self.select(group, config=config, **select_args)
        if selection.implementation is None:
            raise NoDriverAvailable(select_args.get("kind") or group, selection.rejections)
        return selection.implementation.cls(config or {}, self.ctx)

    def _reject_reason(
        self,
        group: str,
        name: str,
        kind: str | None,
        config: dict[str, Any],
        resource_type: str | None,
    ) -> str | None:
        impl = self.registry.get(group, name)
        if impl is None:
            return "not installed (no implementation registered under this name)"
        if group == "backends" and kind and kind not in impl.provides:
            return f"does not provide '{kind}'"
        if impl.hosts is not None and self.ctx.os not in impl.hosts:
            return f"not supported on host OS '{self.ctx.os}'"
        if config.get("tool_host") and not impl.runs_on:
            return "can't run its tool on another host ('runs_on')"
        for exe in impl.requires_exe:
            if self.ctx.which(exe) is None:
                return f"executable '{exe}' not found on PATH"
        if resource_type and impl.resource_types is not None and resource_type not in impl.resource_types:
            return f"cannot drive resource type '{resource_type}'"
        check = getattr(impl.cls, "check_available", None)
        if check is not None:
            try:
                reason = check(self.ctx, config)
            except Exception as exc:  # noqa: BLE001 - a failing check is a rejection reason
                return f"availability check failed: {type(exc).__name__}: {exc}"
            if reason:
                return str(reason)
        return None
