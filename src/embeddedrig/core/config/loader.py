"""Loads and merges bench, board, target and API profiles.

Problems are collected rather than raised, so one broken file doesn't hide the others:
``errors`` are files that could not be loaded, ``target_problems`` are broken references in a
loaded target, ``warnings`` are things like unset environment variables.

Profiles come from one folder or several, searched like ``PATH``: a name found in two of them is
taken from the first, so a bench can add to the shipped profiles and override some.
"""

from __future__ import annotations

import os
import re
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ValidationError

from embeddedrig.core.config.models import (
    BenchProfile,
    BoardProfile,
    CapabilitySpec,
    InterfaceSpec,
    TargetProfile,
    unknown_key,
)
from embeddedrig.core.errors import ConfigError, EmbeddedRigError
from embeddedrig.core.factory.registry import Implementation, Registry
from embeddedrig.core.renamed import update_target
from embeddedrig.core.states import parse_step
from embeddedrig.device.api.operations import ApiSpec

_SINGULAR = {"benches": "bench", "boards": "board", "targets": "target", "apis": "api"}
_ENV = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-([^}]*))?\}")


@dataclass
class ProfileSet:
    roots: list[Path]
    benches: dict[str, BenchProfile] = field(default_factory=dict)
    boards: dict[str, BoardProfile] = field(default_factory=dict)
    targets: dict[str, TargetProfile] = field(default_factory=dict)
    apis: dict[str, ApiSpec] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    target_problems: dict[str, list[str]] = field(default_factory=dict)
    old_names: dict[str, list[str]] = field(default_factory=dict)  # target -> what it still uses
    sources: dict[str, str] = field(default_factory=dict)  # "targets/<name>" -> file in its folder
    origins: dict[str, Path] = field(default_factory=dict)  # "targets/<name>" -> that folder


def profile_folders(value: str) -> list[Path]:
    """The folders in a ``PATH``-like list, as absolute paths."""
    return [Path(part).expanduser().resolve() for part in value.split(os.pathsep) if part]


def default_profile_folders(env: Mapping[str, str] = os.environ) -> list[Path]:
    """``$EMBEDDEDRIG_PROFILES``, else ``./profiles``; without either the examples in the installed
    package, which need no hardware."""
    folders = profile_folders(env.get("EMBEDDEDRIG_PROFILES") or "profiles")
    examples = Path(__file__).parents[2] / "example_profiles"
    return [examples] if not env.get("EMBEDDEDRIG_PROFILES") and not folders[0].is_dir() and examples.is_dir() else folders


def expand_env(value: Any, env: Mapping[str, str], unresolved: set[str]) -> Any:
    """Expand ``${VAR}`` and ``${VAR:-default}`` in all strings; unset ones stay literal."""
    if isinstance(value, str):

        def sub(m: re.Match[str]) -> str:
            name, default = m.group(1), m.group(2)
            if name in env:
                return env[name]
            if default is not None:
                return default
            unresolved.add(name)
            return m.group(0)

        return _ENV.sub(sub, value)
    if isinstance(value, dict):
        return {k: expand_env(v, env, unresolved) for k, v in value.items()}
    if isinstance(value, list):
        return [expand_env(v, env, unresolved) for v in value]
    return value


def load_profiles(
    roots: Path | Sequence[Path], registry: Registry, env: Mapping[str, str] | None = None
) -> ProfileSet:
    env = os.environ if env is None else env
    ps = ProfileSet(roots=[roots] if isinstance(roots, Path) else list(roots))
    for root in ps.roots:
        if root.is_dir():
            _load_folder(root, registry, env, ps)
        else:
            ps.errors.append(f"profiles directory not found: {root}")
    for name, target in ps.targets.items():
        problems = check_target(target, ps, registry) + ps.old_names.get(name, [])
        if problems:
            ps.target_problems[name] = problems
    return ps


def _load_folder(root: Path, registry: Registry, env: Mapping[str, str], ps: ProfileSet) -> None:
    for folder, model, key, store in (
        ("benches", BenchProfile, "bench", ps.benches),
        ("boards", BoardProfile, "board", ps.boards),
        ("targets", TargetProfile, "target", ps.targets),
    ):
        for path, data in _read_folder(root, folder, env, ps):
            old_names = update_target(data) if folder == "targets" else []
            try:
                profile = model.model_validate(data)
            except ValidationError as exc:
                ps.errors.append(f"{_label(ps, root, path)}: {_short(exc)}")
                continue
            if isinstance(profile, BenchProfile):
                mistakes = profile.mistakes + _resource_mistakes(profile, registry)
                ps.warnings += [f"{_label(ps, root, path)}: {m}" for m in mistakes]
            _store(ps, folder, getattr(profile, key), profile, store, root, path)
            if old_names and store[getattr(profile, key)] is profile:
                ps.old_names[getattr(profile, key)] = old_names

    for path, data in _read_folder(root, "apis", env, ps):
        try:
            spec = _load_api(registry, data, _label(ps, root, path), path.parent)
        except EmbeddedRigError as exc:
            ps.errors.append(str(exc))
            continue
        ps.warnings += [f"{_label(ps, root, path)}: {warning}" for warning in spec.warnings]
        _store(ps, "apis", spec.name, spec, ps.apis, root, path)


def check_target(t: TargetProfile, ps: ProfileSet, registry: Registry) -> list[str]:
    """Unknown keys, states that can't run and broken references of one target."""
    problems = list(t.mistakes)
    for name, suite in t.tests.items():
        problems += [f"tests.{name}: {m}" for m in suite.mistakes]
    if others := sorted(t.safety.keys() - {"allow"}):
        problems.append(f"safety: unknown key '{others[0]}' is ignored, only 'allow' is known")
    for name, steps in t.states.items():
        for step in steps:
            try:
                parse_step(step)
            except ConfigError as exc:
                problems.append(f"states.{name}: {exc}")
    if t.board not in ps.boards:
        problems.append(f"board '{t.board}' not found")
    bench = ps.benches.get(t.bench)
    if bench is None:
        problems.append(f"bench '{t.bench}' not found")
    if t.api and t.api not in ps.apis:
        problems.append(f"api '{t.api}' not found")

    def check_resource(ref: str, where: str) -> None:
        if bench is not None and t.resource_name(ref) not in bench.resources:
            problems.append(f"{where}: resource '{ref}' not found on bench '{bench.bench}'")

    for alias, ref in t.uses.items():
        check_resource(ref, f"uses.{alias}")
    for kind, cap in t.capabilities.items():
        if cap.resource:
            check_resource(cap.resource, f"capabilities.{kind}")
        if cap.runs_on:
            check_resource(cap.runs_on, f"capabilities.{kind}.runs_on")
            host = bench.resources.get(t.resource_name(cap.runs_on)) if bench else None
            if host is not None and host.type != "tool_host":
                problems.append(f"capabilities.{kind}.runs_on: '{cap.runs_on}' is a {host.type}, not a tool_host")
        if cap.powers and kind != "power":
            problems.append(f"capabilities.{kind}: 'powers' belongs to the power capability")
        if cap.slots and kind != "flash":
            problems.append(f"capabilities.{kind}: 'slots' belongs to the flash capability")
        for ref in cap.powers:
            check_resource(ref, f"capabilities.{kind}.powers")
            if cap.resource and t.resource_name(ref) == t.resource_name(cap.resource):
                problems.append(f"capabilities.{kind}.powers: '{ref}' is the outlet itself")
        if cap.via:
            other = t.capabilities.get(cap.via)
            if other is None:
                problems.append(f"capabilities.{kind}: via '{cap.via}' is not a capability of this target")
            elif other.via:
                problems.append(f"capabilities.{kind}: via '{cap.via}' must name a capability with a driver")
        mistakes = _setting_mistakes(_users(t, kind, cap, bench, registry), cap, _CORE_SETTINGS.get(kind, ()))
        problems += [f"capabilities.{kind}: {m}" for m in mistakes]
    for name, iface in t.interfaces.items():
        if iface.resource:
            check_resource(iface.resource, f"interfaces.{name}")
        users = [registry.get("transports", iface.transport), registry.get("protocols", iface.protocol)]
        problems += [f"interfaces.{name}: {m}" for m in _setting_mistakes(users, iface)]
    gdb = t.gdb if isinstance(t.gdb, dict) else ({"": t.gdb} if t.gdb else {})
    for core, spec in gdb.items():
        where = f"gdb.{core}" if core else "gdb"
        check_resource(spec.resource, where)
        problems += [f"{where}: {m}" for m in spec.mistakes]
    if "debug" in t.capabilities and not gdb:
        problems.append("capabilities.debug: needs a gdb block (where the debugger connects)")
    if t.default_interface and t.default_interface not in t.interfaces:
        problems.append(f"interfaces.default: '{t.default_interface}' is not an interface of this target")
    for signal, channels in t.wiring.items():
        for instrument, channel in channels.items():
            check_resource(channel.split(".", 1)[0], f"wiring.{signal}.{instrument}")
    return problems


# What the core itself reads from a capability's block, next to its driver
_CORE_SETTINGS = {"console": {"eol", "baud"}, "update": {"interface", "image"}}


def _users(
    t: TargetProfile, kind: str, cap: CapabilitySpec, bench: BenchProfile | None, registry: Registry
) -> list[Implementation | None]:
    """The implementation that reads the capability's keys, if the profile says which one it is."""
    if cap.via:
        return [None]
    if cap.driver and cap.driver != "auto":
        return [registry.get("updaters" if kind == "update" else "backends", cap.driver)]
    res = bench.resources.get(t.resource_name(cap.resource)) if bench and cap.resource else None
    return [registry.get("backends", res.backend) if res and res.backend and not cap.driver else None]


def _setting_mistakes(
    users: list[Implementation | None], spec: CapabilitySpec | InterfaceSpec, core: Collection[str] = ()
) -> list[str]:
    """Keys that none of the implementations reads; nothing if one of them doesn't say what it reads."""
    if any(user is None or user.settings is None for user in users):
        return []
    known = set(core).union(*(user.settings for user in users))
    names = " and ".join(user.name for user in users)
    return [unknown_key(k, known, f"isn't one of {names}") for k in spec.params if k not in known]


def _resource_mistakes(bench: BenchProfile, registry: Registry) -> list[str]:
    out = []
    for name, res in bench.resources.items():
        impl = registry.get("backends", res.backend) if res.backend else None
        if impl is not None and impl.resource_settings is not None:
            out += [f"resources.{name}: " + unknown_key(k, impl.resource_settings, f"isn't one of {impl.name}")
                    for k in res.params if k not in impl.resource_settings]
    return out


def _read_folder(root: Path, folder: str, env: Mapping[str, str], ps: ProfileSet):
    directory = root / folder
    if not directory.is_dir():
        return
    for path in sorted(directory.glob("*.y*ml")):
        try:
            data = yaml.safe_load(path.read_text())
        except yaml.YAMLError as exc:
            ps.errors.append(f"{_label(ps, root, path)}: invalid YAML: {exc}")
            continue
        if not isinstance(data, dict):
            ps.errors.append(f"{_label(ps, root, path)}: expected a mapping at top level")
            continue
        unresolved: set[str] = set()
        data = expand_env(data, env, unresolved)
        for var in sorted(unresolved):
            ps.warnings.append(f"{_label(ps, root, path)}: environment variable {var} is not set")
        yield path, data


def _load_api(registry: Registry, data: dict[str, Any], source: str, folder: Path) -> ApiSpec:
    provider_name = data.get("provider", "yaml")
    impl = registry.get("api_providers", provider_name)
    if impl is None:
        installed = ", ".join(i.name for i in registry.all("api_providers")) or "none"
        raise ConfigError(f"{source}: API provider '{provider_name}' not installed (installed: {installed})")
    return impl.cls({"folder": str(folder)}, None).load(data, source)


def _store(ps: ProfileSet, folder: str, name: str, obj: BaseModel | ApiSpec, store: dict, root: Path, path: Path) -> None:
    key = f"{folder}/{name}"
    if name in store:
        if ps.origins[key] != root:
            return  # overridden by an earlier folder
        kind = _SINGULAR[folder]
        ps.errors.append(f"{_label(ps, root, path)}: duplicate {kind} '{name}' (also in {ps.sources[key]})")
        return
    store[name] = obj
    ps.sources[key] = str(path.relative_to(root))
    ps.origins[key] = root


def _label(ps: ProfileSet, root: Path, path: Path) -> str:
    """The file in messages: in full when there are several folders it could be in."""
    return str(path if len(ps.roots) > 1 else path.relative_to(root))


def _short(exc: ValidationError) -> str:
    return "; ".join(
        f"{'.'.join(str(p) for p in err['loc']) or '<root>'}: {err['msg']}" for err in exc.errors()
    )
