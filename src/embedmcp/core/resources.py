"""Checks whether bench resources are present: ports, endpoints, instruments."""

from __future__ import annotations

import os
import socket
from dataclasses import asdict, dataclass
from typing import Any

from embedmcp.core.config.models import Resource
from embedmcp.core.factory.registry import Registry
from embedmcp.core.host import HostContext

OK, UNAVAILABLE, UNRESOLVED, UNKNOWN = "ok", "unavailable", "unresolved", "unknown"


@dataclass(frozen=True)
class ResourceStatus:
    name: str
    type: str
    status: str
    detail: str = ""

    def to_dict(self) -> dict[str, str]:
        return asdict(self)


def probe_resource(
    name: str, res: Resource, registry: Registry, ctx: HostContext, timeout: float = 0.3
) -> ResourceStatus:
    def status(s: str, detail: str = "") -> ResourceStatus:
        return ResourceStatus(name, res.type, s, detail)

    params = res.params
    unresolved = sorted({v for v in _strings(params) if "${" in v})
    if unresolved:
        return status(UNRESOLVED, f"unset environment variable in {', '.join(unresolved)}")

    if res.type == "serial_port":
        if "path" in params:
            path = str(params["path"])
            if path.startswith("socket://"):
                host, _, port = path.removeprefix("socket://").split("?")[0].rpartition(":")
                return _probe_tcp(status, host, port, timeout)
            if "://" in path:
                return status(UNKNOWN, f"{path}: checked when it is opened")
            return status(OK, path) if os.path.exists(path) else status(UNAVAILABLE, f"{path} does not exist")
        if "match" in params:
            return _probe_usb_serial(status, params["match"])
        return status(UNKNOWN, "neither 'path' nor 'match' given")

    if res.type == "network_endpoint":
        host, port = params.get("host"), params.get("port")
        if not host or not port:
            return status(UNKNOWN, "no host/port to probe")
        return _probe_tcp(status, str(host), str(port), timeout)

    if res.backend:
        impl = registry.get("backends", res.backend)
        if impl is None:
            return status(UNKNOWN, f"backend '{res.backend}' not installed")
        check = getattr(impl.cls, "check_available", None)
        reason = check(ctx, {"resource": res.model_dump()}) if check else None
        return status(UNAVAILABLE, reason) if reason else status(OK, f"backend '{res.backend}' available")

    return status(UNKNOWN, f"no check for resource type '{res.type}'")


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
        return status(UNKNOWN, "install embedmcp[serial] to match USB serial ports")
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
