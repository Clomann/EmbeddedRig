"""Checks whether bench resources are present: ports, endpoints, instruments."""

from __future__ import annotations

import socket
import time
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from typing import Any

from embeddedrig.bench.tool_host import RESOURCE_TYPE as TOOL_HOST
from embeddedrig.bench.tool_host import check_tool_host
from embeddedrig.core.config.models import Resource
from embeddedrig.core.errors import ConfigError, EmbeddedRigError, ResourceUnavailable
from embeddedrig.core.factory.registry import Registry
from embeddedrig.core.host import HostContext, serial_path_mistake, serial_path_problem

OK, UNAVAILABLE, UNRESOLVED, UNKNOWN = "ok", "unavailable", "unresolved", "unknown"
OFF = "off"  # powered on demand (decision 0007) and switched off: it is switched on when used


@dataclass(frozen=True)
class ResourceStatus:
    name: str
    type: str
    status: str
    detail: str = ""

    def to_dict(self) -> dict[str, str]:
        return asdict(self)


def open_switch(name: str, outlet: Resource, registry: Registry, ctx: HostContext) -> tuple[Any, Any]:
    """The backend session and the power switch of the ``power_switch`` resource ``name``; the
    caller closes the session."""
    impl = registry.get("backends", outlet.backend) if outlet.backend else None
    if impl is None or "power" not in getattr(impl.cls, "PROVIDES", ()):
        raise ConfigError(f"power switch '{name}': no installed backend '{outlet.backend}' that switches power")
    config = {"resource": outlet.model_dump(), "board": None}
    check = getattr(impl.cls, "check_available", None)
    reason = check(ctx, config) if check else None
    if reason:
        raise ResourceUnavailable(f"power switch '{name}': {reason}", resource=name)
    session = impl.cls(config, ctx)
    return session, session.capability("power")


def outlet_state(name: str, outlet: Resource, registry: Registry, ctx: HostContext) -> bool | None:
    """Whether the outlet is on, ``None`` when its switch can't tell or can't be reached."""
    try:
        session, switch = open_switch(name, outlet, registry, ctx)
    except EmbeddedRigError:
        return None
    try:
        return switch.state()
    except EmbeddedRigError:
        return None
    finally:
        session.close()


def off_outlet(res: Resource, outlets: Mapping[str, Resource], registry: Registry, ctx: HostContext) -> str | None:
    """The first outlet that is off, of a resource powered on demand."""
    switches = res.power.switches if res.power else []
    return next((s for s in switches if s in outlets and outlet_state(s, outlets[s], registry, ctx) is False), None)


def probe_resource(
    name: str,
    res: Resource,
    registry: Registry,
    ctx: HostContext,
    timeout: float = 0.3,
    *,
    outlets: Mapping[str, Resource] | None = None,
) -> ResourceStatus:
    """Whether the resource is present. ``outlets``: the bench's resources, to look up the power
    switches of one powered on demand; while one of them is off, it is ``off`` and isn't checked. A backend's
    ``check_present`` (the instrument itself, e.g. an analyzer its server lists) is used where it
    has one, else its ``check_available``."""

    def status(s: str, detail: str = "") -> ResourceStatus:
        return ResourceStatus(name, res.type, s, detail)

    params = res.params
    unresolved = _unresolved(res)
    if unresolved:
        return status(UNRESOLVED, unresolved)
    if outlets is not None and (off := off_outlet(res, outlets, registry, ctx)):
        return status(OFF, f"its outlet {off} is off; it is switched on when used")

    if res.type == "serial_port":
        if "path" in params:
            path = str(params["path"])
            if path.startswith("socket://"):
                host, _, port = path.removeprefix("socket://").split("?")[0].rpartition(":")
                return _probe_tcp(status, host, port, timeout)
            if "://" in path:
                return status(UNKNOWN, f"{path}: checked when it is opened")
            problem = serial_path_problem(path)
            return status(UNAVAILABLE, problem) if problem else status(OK, path)
        if "match" in params:
            return _probe_usb_serial(status, params["match"])
        return status(UNKNOWN, "neither 'path' nor 'match' given")

    if res.type == "network_endpoint":
        host, port = params.get("host"), params.get("port")
        if not host or not port:
            return status(UNKNOWN, "no host/port to probe")
        return _probe_tcp(status, str(host), str(port), timeout)

    if res.type == TOOL_HOST:
        reason = check_tool_host(res.model_dump())
        return status(UNAVAILABLE, reason) if reason else status(OK, f"{params.get('ssh')} answers")

    if res.backend:
        impl = registry.get("backends", res.backend)
        if impl is None:
            return status(UNKNOWN, f"backend '{res.backend}' not installed")
        # the instrument itself where the backend can tell (check_present), else its tool or server
        check = getattr(impl.cls, "check_present", None) or getattr(impl.cls, "check_available", None)
        reason = check(ctx, {"resource": res.model_dump()}) if check else None
        return status(UNAVAILABLE, reason) if reason else status(OK, f"backend '{res.backend}' available")

    return status(UNKNOWN, f"no check for resource type '{res.type}'")


def config_mistake(res: Resource) -> str | None:
    """Why the resource can never be present, as it is configured; ``None`` for one that may just
    be away."""
    path = res.params.get("path") if res.type == "serial_port" else None
    return _unresolved(res) or (serial_path_mistake(str(path)) if path and "://" not in str(path) else None)


def _unresolved(res: Resource) -> str | None:
    found = sorted({v for v in _strings(res.params) if "${" in v})
    return f"unset environment variable in {', '.join(found)}" if found else None


def wait_until_present(
    resources: Mapping[str, Resource],
    registry: Registry,
    ctx: HostContext,
    timeout: float,
    interval: float = 0.2,
) -> dict[str, dict[str, Any]]:
    """Check the resources until each one is present (``ok``) or can't be checked
    (``unknown``), at most ``timeout`` seconds; per resource its last status, detail and when
    it was found (``after_s``, ``None`` if it wasn't)."""
    start = time.monotonic()
    out: dict[str, dict[str, Any]] = {}
    left = dict(resources)
    while True:
        for name, res in list(left.items()):
            s = probe_resource(name, res, registry, ctx)
            found = s.status in (OK, UNKNOWN)
            out[name] = {"status": s.status, "detail": s.detail,
                         "after_s": round(time.monotonic() - start, 3) if found else None}
            if found:
                del left[name]
        if not left or time.monotonic() - start >= timeout:
            return out
        time.sleep(interval)


def _probe_tcp(status: Any, host: str, port: str, timeout: float) -> ResourceStatus:
    try:
        with socket.create_connection((host, int(port)), timeout=timeout):
            return status(OK, f"{host}:{port} reachable")
    except (OSError, ValueError) as exc:
        return status(UNAVAILABLE, f"{host}:{port} not reachable ({getattr(exc, 'strerror', None) or exc})")


def _probe_usb_serial(status: Any, match: dict[str, Any]) -> ResourceStatus:
    try:
        from serial.tools import list_ports
    except ImportError:
        return status(UNKNOWN, "install embeddedrig[serial] to match USB serial ports")
    for port in list_ports.comports():
        if all(str(getattr(port, k, None)).lower() == str(v).lower() for k, v in _usb_keys(match)):
            return status(OK, port.device)
    return status(UNAVAILABLE, f"no USB serial port matching {match}")


def _usb_keys(match: dict[str, Any]) -> list[tuple[str, Any]]:
    keys = {"serial": "serial_number"}
    out = []
    for k, v in match.items():
        if k in ("vid", "pid") and isinstance(v, int):
            out.append((k, v))
        else:
            out.append((keys.get(k, k), v))
    return out


def _strings(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [s for v in value.values() for s in _strings(v)]
    if isinstance(value, list):
        return [s for v in value for s in _strings(v)]
    return []
