"""The core's facade for front ends: everything an MCP tool, fixture or CLI command does.

Front ends call ``Lab`` methods and pass the returned ``Result`` through unchanged.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from embedmcp.bench.capabilities import CAPABILITY_INTERFACES
from embedmcp.core.config.loader import load_profiles
from embedmcp.core.errors import ConfigError, EmbedMCPError
from embedmcp.core.factory import Factory, Registry, Selection
from embedmcp.core.host import HostContext
from embedmcp.core.leases import LeaseManager, default_state_dir
from embedmcp.core.resources import probe_resource
from embedmcp.core.results import Result
from embedmcp.core.runtime import TargetRuntime
from embedmcp.core.target import Target, TargetRegistry

# capability kind -> registry group (everything else is a bench backend)
_CAPABILITY_GROUPS = {"update": "updaters"}


def _guarded(fn: Callable[..., Result]) -> Callable[..., Result]:
    def wrapper(*args: Any, **kwargs: Any) -> Result:
        try:
            return fn(*args, **kwargs)
        except EmbedMCPError as err:
            return Result.failure(err)

    wrapper.__name__ = fn.__name__
    wrapper.__doc__ = fn.__doc__
    return wrapper


class Lab:
    def __init__(
        self,
        profiles_root: Path,
        *,
        registry: Registry | None = None,
        ctx: HostContext | None = None,
        env: Mapping[str, str] | None = None,
        state_dir: Path | None = None,
        holder: str | None = None,
    ) -> None:
        self.profiles_root = Path(profiles_root)
        self.registry = registry or Registry.from_entry_points()
        self.ctx = ctx or HostContext.current()
        self.factory = Factory(self.registry, self.ctx)
        self._env = env
        self.leases = LeaseManager(Path(state_dir or default_state_dir()) / "leases")
        self.holder = holder or f"{Path(sys.argv[0]).name or 'embedmcp'}:{os.getpid()}"
        self._runtimes: dict[str, TargetRuntime] = {}
        self.reload()

    def reload(self) -> None:
        self.profiles = load_profiles(self.profiles_root, self.registry, self._env)
        self.targets = TargetRegistry(self.profiles)

    def _profile_warnings(self) -> list[str]:
        return [f"profile error: {e}" for e in self.profiles.errors] + self.profiles.warnings + [
            f"plugin error: {e}" for e in self.registry.load_errors
        ]

    # -- discovery ---------------------------------------------------------------------
    @_guarded
    def list_targets(self) -> Result:
        """All targets with board, bench, API and the number of configuration problems."""
        targets = [self.targets.get(n).summary() for n in self.targets.names()]
        return Result.success(
            f"{len(targets)} target(s): {', '.join(t['name'] for t in targets) or 'none'}",
            {"targets": targets, "profiles": str(self.profiles_root)},
            warnings=self._profile_warnings(),
        )

    @_guarded
    def describe_target(self, name: str) -> Result:
        """Capabilities with selected drivers, interfaces, operations, states, actions, signals."""
        t = self.targets.get(name)
        caps = {kind: self._describe_capability(t, kind) for kind in t.profile.capabilities}
        ifaces = {n: self._describe_interface(t, n) for n in t.profile.interfaces}
        ops = []
        if t.api:
            for op in t.api.operations.values():
                d = op.describe()
                d["interfaces"] = [i for i in d["interfaces"] if i in t.profile.interfaces]
                ops.append(d)

        warnings = [f"config: {p}" for p in t.problems]
        warnings += [f"capability '{k}': {c['problem']}" for k, c in caps.items() if c.get("problem")]
        warnings += [f"interface '{k}': {i['problem']}" for k, i in ifaces.items() if i.get("problem")]

        n_caps = sum(1 for c in caps.values() if c["selected"])
        n_ifaces = sum(1 for i in ifaces.values() if i["usable"])
        data = {
            "name": t.name,
            "description": t.profile.description,
            "board": t.board.model_dump() if t.board else t.profile.board,
            "bench": t.profile.bench,
            "capabilities": caps,
            "interfaces": ifaces,
            "default_interface": t.profile.default_interface,
            "operations": ops,
            "states": {k: v for k, v in t.profile.states.items()},
            "actions": {
                k: {"description": a.description, "args": a.args, "dangerous": a.dangerous}
                for k, a in t.profile.actions.items()
            },
            "signals": t.profile.wiring,
            "lease": self._lease_info(t.name),
        }
        summary = (
            f"{t.name}: {n_caps}/{len(caps)} capabilities and {n_ifaces}/{len(ifaces)} interfaces "
            f"usable, {len(ops)} operation(s)"
        )
        return Result.success(summary, data, warnings=warnings)

    @_guarded
    def bench_status(self, bench: str | None = None) -> Result:
        """Probe the resources of one bench (or all benches)."""
        names = [bench] if bench else sorted(self.profiles.benches)
        out: dict[str, Any] = {}
        counts: dict[str, int] = {}
        for b in names:
            profile = self.profiles.benches.get(b)
            if profile is None:
                raise ConfigError(f"unknown bench '{b}'", available=sorted(self.profiles.benches))
            statuses = [
                probe_resource(n, r, self.registry, self.ctx) for n, r in profile.resources.items()
            ]
            out[b] = {s.name: s.to_dict() for s in statuses}
            for s in statuses:
                counts[s.status] = counts.get(s.status, 0) + 1
        summary = ", ".join(f"{v} {k}" for k, v in sorted(counts.items())) or "no resources"
        return Result.success(f"{', '.join(names)}: {summary}", {"benches": out})

    @_guarded
    def registry_info(self) -> Result:
        """Installed implementations per group."""
        data = self.registry.describe()
        total = sum(len(v) for k, v in data.items() if k != "load_errors")
        return Result.success(f"{total} implementation(s) installed", data, warnings=self._profile_warnings())

    # -- lifecycle ---------------------------------------------------------------------
    @_guarded
    def acquire(self, name: str) -> Result:
        """Lease a target and its bench resources for this process until ``release``."""
        held = name in self._runtimes
        rt = self._runtime(name)
        verb = "already held" if held else "acquired"
        return Result.success(f"{name}: lease {verb} by {self.holder}", rt.info())

    @_guarded
    def release(self, name: str) -> Result:
        """Close the target's sessions (ports, probes) and release its lease."""
        self.targets.get(name)
        rt = self._runtimes.pop(name, None)
        if rt is None:
            return Result.success(f"{name}: no lease held here", {"released": False})
        errors = rt.close()
        return Result.success(
            f"{name}: lease released", {"released": True}, warnings=[f"close: {e}" for e in errors]
        )

    def close(self) -> None:
        """Release every lease and session held by this Lab."""
        for name in list(self._runtimes):
            self._runtimes.pop(name).close()

    def _runtime(self, name: str) -> TargetRuntime:
        """The target's runtime; takes the lease on first use and keeps it."""
        rt = self._runtimes.get(name)
        if rt is None or not rt.lease.active:
            rt = TargetRuntime(self.targets.get(name), self.leases, self.holder)
            self._runtimes[name] = rt
        return rt

    def _lease_info(self, name: str) -> dict[str, Any] | None:
        if name in self._runtimes:
            return self._runtimes[name].info()
        other = self.leases.holder(f"target:{name}")
        return {**other, "held_here": False} if other is not None else None

    # -- helpers -----------------------------------------------------------------------
    def _describe_capability(self, t: Target, kind: str) -> dict[str, Any]:
        spec = t.profile.capabilities[kind]
        out: dict[str, Any] = {}
        if kind not in CAPABILITY_INTERFACES and kind not in _CAPABILITY_GROUPS:
            out["problem"] = f"unknown capability kind '{kind}'"
        if spec.via:
            other = t.profile.capabilities.get(spec.via)
            if other is None or other.via:
                return {**out, "via": spec.via, "selected": None, "problem": f"invalid via '{spec.via}'"}
            base = self._select_capability(t, spec.via)
            impl = base.implementation
            out.update(via=spec.via, **base.describe())
            if impl is not None and kind not in impl.provides:
                out["selected"] = None
                out["problem"] = f"'{impl.name}' (used for {spec.via}) does not provide '{kind}'"
            return out
        sel = self._select_capability(t, kind)
        out.update(sel.describe())
        if spec.resource:
            out["resource"] = t.profile.resource_name(spec.resource)
        if not sel.ok:
            out.setdefault("problem", "no implementation available")
        return out

    def _select_capability(self, t: Target, kind: str) -> Selection:
        spec = t.profile.capabilities[kind]
        group = _CAPABILITY_GROUPS.get(kind, "backends")
        resource = t.resource(spec.resource)[1] if spec.resource else None
        config = {**spec.params, "resource": resource.model_dump() if resource else None}
        return self.factory.select(
            group,
            kind=kind if group == "backends" else None,
            driver=spec.driver,
            prefer=spec.prefer,
            config=config,
            resource_type=resource.type if resource else None,
        )

    def _describe_interface(self, t: Target, name: str) -> dict[str, Any]:
        spec = t.profile.interfaces[name]
        resource = t.resource(spec.resource)[1] if spec.resource else None
        config = {**spec.params, "resource": resource.model_dump() if resource else None}
        tr = self.factory.select(
            "transports", driver=spec.transport, config=config, resource_type=resource.type if resource else None
        )
        pr = self.factory.select("protocols", driver=spec.protocol, config=config)
        out: dict[str, Any] = {
            "transport": tr.describe(),
            "protocol": pr.describe(),
            "resource": t.profile.resource_name(spec.resource) if spec.resource else None,
        }
        problems = []
        if not tr.ok:
            problems.append(f"transport '{spec.transport}' unavailable")
        if not pr.ok:
            problems.append(f"protocol '{spec.protocol}' unavailable")
        if tr.ok and pr.ok:
            kind = getattr(tr.implementation.cls, "KIND", None)
            needs = getattr(pr.implementation.cls, "REQUIRES_TRANSPORT", None)
            if needs and kind != needs:
                problems.append(f"protocol '{spec.protocol}' needs a {needs} transport, '{spec.transport}' is {kind}")
        out["usable"] = not problems
        if problems:
            out["problem"] = "; ".join(problems)
        return out
