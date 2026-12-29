"""REST/JSON protocol: an operation is a method, a path and a JSON body template.

Binding keys (all strings may contain ``{arg}``, or ``{arg?}`` for an optional one)::

    { method: PUT, path: /api/mode, query: { verbose: "{verbose}" },
      body: { mode: "{mode}" }, headers: {...}, ok_status: [200, 204],
      result: $.firmware | { fw: $.firmware, hw: $.hw_rev } }

In a query a list is sent as one ``key=value`` per item, and booleans as ``true`` and ``false``.
A ``body`` that fills to bytes (e.g. ``"{image}"``) is sent as is, as
``application/octet-stream``; any other body as JSON. Without ``ok_status`` any 2xx is success.
Without ``result`` the whole JSON answer (or ``None`` for an empty body) is the result. With
``retry: false`` a GET isn't sent again when its answer is lost, for one that makes the device
act; so it is for every ``command`` of the API and an update's ``activate``.
"""

from __future__ import annotations

import json
import urllib.parse
from typing import Any

from embeddedrig.core.errors import DeviceError, UnreadableAnswer
from embeddedrig.device.protocols.base import DeviceProtocol
from embeddedrig.device.protocols.templates import MISSING, extract, fill
from embeddedrig.device.transports.base import RequestTransport, TransferProgress


class RestJsonProtocol(DeviceProtocol):
    REQUIRES_TRANSPORT = "request"
    SETTINGS = frozenset()

    def bind(self, transport: RequestTransport) -> None:
        self.transport = transport

    def call(
        self,
        binding: dict[str, Any],
        args: dict[str, Any],
        timeout: float | None = None,
        *,
        progress: TransferProgress | None = None,
    ) -> Any:
        method = str(binding.get("method", "GET")).upper()
        path = urllib.parse.quote(str(fill(binding.get("path", "/"), args)), safe="/:@")
        query = {k: v for k, v in (fill(binding.get("query") or {}, args)).items() if v is not None}
        if query:
            path += "?" + urllib.parse.urlencode({k: _query(v) for k, v in query.items()}, doseq=True)
        body = None
        headers = {str(k): str(v) for k, v in (fill(binding.get("headers") or {}, args)).items()}
        value = fill(binding["body"], args) if "body" in binding else MISSING
        if value is not MISSING:
            if isinstance(value, bytes):
                body = value
                headers.setdefault("Content-Type", "application/octet-stream")
            else:
                body = json.dumps(value).encode()
                headers.setdefault("Content-Type", "application/json")
        resp = self.transport.request(
            method, path, body=body, headers=headers, timeout=timeout, progress=progress,
            retry=bool(binding.get("retry", True)),
        )

        ok = binding.get("ok_status")
        if not (resp.status in ok if ok else 200 <= resp.status < 300):
            raise DeviceError(
                f"{method} {path} returned HTTP {resp.status}",
                status=resp.status,
                body=resp.body.decode(errors="replace")[:2000],
            )
        if not resp.body.strip():
            return None
        try:
            data = json.loads(resp.body)
        except ValueError as exc:
            raise UnreadableAnswer(
                f"{method} {path}: answer is not JSON", body=resp.body[:500].decode(errors="replace")
            ) from exc
        return extract(data, binding.get("result"))

    def request(self, method: str, path: str, body: Any = None) -> dict[str, Any]:
        """Raw request for exploration: any method and path, JSON or text body."""
        data, headers = None, {}
        if body is not None:
            data = body.encode() if isinstance(body, str) else json.dumps(body).encode()
            if not isinstance(body, str):
                headers["Content-Type"] = "application/json"
        resp = self.transport.request(method.upper(), path, body=data, headers=headers)
        text = resp.body.decode(errors="replace")
        try:
            parsed: Any = json.loads(text) if text.strip() else None
        except ValueError:
            parsed = text
        return {"status": resp.status, "headers": resp.headers, "body": parsed}


def _query(value: Any) -> Any:
    if isinstance(value, list):
        return [_query(v) for v in value]
    return str(value).lower() if isinstance(value, bool) else value
