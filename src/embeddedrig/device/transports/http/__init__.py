"""HTTP(S) transport for request/response device interfaces.

Interface parameters (the resource gives ``host`` and ``port``)::

    rest: { transport: http, resource: dut-net, protocol: rest-json,
            scheme: http, timeout: 3.0, retries: 1, health: /api/health,
            headers: { X-Key: abc }, token: "...", verify_tls: true }

With a ``progress`` callback the body goes out in chunks and each chunk is reported once
the connection took it, so the count runs ahead of the device by what the socket buffers
hold. GET and HEAD are retried ``retries`` times when the device can't be reached or is busy
(409, 503: Zephyr's HTTP server, for one, serves a path to one client at a time). Other HTTP
error statuses are returned as responses; only an unreachable device raises.
"""

from __future__ import annotations

import ssl
import time
import urllib.error
import urllib.request
from collections.abc import Iterator
from typing import Any

from embeddedrig.core.errors import ResourceUnavailable
from embeddedrig.core.host import HostContext
from embeddedrig.device.transports.base import RequestTransport, Response, TransferProgress

_CHUNK = 16 * 1024
_BUSY = (409, 503)  # the device is busy: a read may be repeated


class HttpTransport(RequestTransport):
    RESOURCE_TYPES = frozenset({"network_endpoint"})

    def __init__(self, config: dict[str, Any], ctx: HostContext) -> None:
        super().__init__(config, ctx)
        res = config.get("resource") or {}
        scheme = str(config.get("scheme") or res.get("scheme") or "http")
        self.base_url = f"{scheme}://{res.get('host')}:{res.get('port')}{res.get('base_path') or ''}"
        self.timeout = float(config.get("timeout", 3.0))
        self.retries = int(config.get("retries", 1))
        self.headers = {str(k): str(v) for k, v in (config.get("headers") or {}).items()}
        if config.get("token"):
            self.headers["Authorization"] = f"Bearer {config['token']}"
        self.health_path: str | None = config.get("health")
        self._ssl: ssl.SSLContext | None = None
        if not config.get("verify_tls", True):  # devices often use self-signed certificates
            self._ssl = ssl.create_default_context()
            self._ssl.check_hostname = False
            self._ssl.verify_mode = ssl.CERT_NONE
        self._open = False

    @classmethod
    def check_available(cls, ctx: HostContext, config: dict[str, Any]) -> str | None:
        res = config.get("resource") or {}
        if not res.get("host") or not res.get("port"):
            return "resource needs 'host' and 'port'"
        unresolved = [k for k in ("host", "port") if "${" in str(res.get(k))]
        return f"unset environment variable in {unresolved[0]}" if unresolved else None

    def open(self) -> None:
        self._open = True

    def close(self) -> None:
        self._open = False

    @property
    def is_open(self) -> bool:
        return self._open

    def request(
        self,
        method: str,
        path: str,
        *,
        body: bytes | None = None,
        headers: dict[str, str] | None = None,
        timeout: float | None = None,
        progress: TransferProgress | None = None,
    ) -> Response:
        url = self.base_url + path
        headers = {**self.headers, **(headers or {})}
        data: Any = body
        if body and progress is not None:
            data = _chunks(body, progress)
            headers["Content-Length"] = str(len(body))
        req = urllib.request.Request(url, data=data, method=method.upper(), headers=headers)
        attempts = 1 + (self.retries if method.upper() in ("GET", "HEAD") else 0)
        for attempt in range(attempts):
            try:
                with urllib.request.urlopen(req, timeout=timeout or self.timeout, context=self._ssl) as resp:
                    return Response(resp.status, resp.read(), dict(resp.headers))
            except urllib.error.HTTPError as err:
                if err.code in _BUSY and attempt + 1 < attempts:
                    err.close()
                    time.sleep(0.2)
                    continue
                return Response(err.code, err.read(), dict(err.headers))
            except (urllib.error.URLError, OSError) as exc:
                if attempt + 1 < attempts:
                    time.sleep(0.2)
                    continue
                reason = getattr(exc, "reason", exc)
                raise ResourceUnavailable(f"device not reachable at {self.base_url}: {reason}", url=url) from exc
        raise AssertionError("unreachable")

    def health(self) -> tuple[bool | None, str]:
        """Whether the health endpoint answers 2xx; ``None`` if no endpoint is configured."""
        if self.health_path is None:
            return None, "no health endpoint configured"
        try:
            status = self.request("GET", self.health_path).status
        except ResourceUnavailable as exc:
            return False, str(exc)
        ok = 200 <= status < 300
        return ok, f"GET {self.health_path}: HTTP {status}"


def _chunks(body: bytes, progress: TransferProgress) -> Iterator[bytes]:
    total = len(body)
    for start in range(0, total, _CHUNK):
        yield body[start : start + _CHUNK]
        progress(min(start + _CHUNK, total), total)  # runs when the connection asks for more
