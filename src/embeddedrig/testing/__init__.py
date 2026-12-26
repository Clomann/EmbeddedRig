"""In-process mocks of every interface, for unit tests and plugin authors.

``mock_registry()`` returns a registry where each group has a ``mock`` implementation.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from embeddedrig.bench.backends.dummy import DummyBackend
from embeddedrig.core.factory import Registry
from embeddedrig.core.host import HostContext
from embeddedrig.device.api.providers.yaml_provider import YamlApiProvider
from embeddedrig.device.protocols.base import DeviceProtocol
from embeddedrig.device.transports.base import (
    RequestTransport,
    Response,
    StreamTransport,
    TransferProgress,
)
from embeddedrig.device.updaters.base import (
    PHASES,
    ImageInfo,
    ProgressCallback,
    Updater,
    UpdateReport,
)

__all__ = [
    "MockProtocol",
    "MockRequestTransport",
    "MockStreamTransport",
    "MockUpdater",
    "RecordingBackend",
    "mock_registry",
]


class RecordingBackend(DummyBackend):
    """Dummy backend that records every capability call in ``calls``."""

    _RECORDED = frozenset({
        "flash", "erase", "reset", "halt", "resume", "read_memory", "write_memory",
        "read_registers", "capture", "measure", "screenshot",
    })

    def __init__(self, config: dict[str, Any], ctx: HostContext) -> None:
        super().__init__(config, ctx)
        self.calls: list[tuple[str, tuple, dict]] = []

    def __getattribute__(self, name: str) -> Any:
        attr = super().__getattribute__(name)
        if name in type(self)._RECORDED:
            calls = super().__getattribute__("calls")

            def recorded(*args: Any, **kwargs: Any) -> Any:
                calls.append((name, args, kwargs))
                return attr(*args, **kwargs)

            return recorded
        return attr


class MockStreamTransport(StreamTransport):
    """Byte stream whose replies come from ``reply(sent_bytes) -> bytes`` (config key)."""

    def __init__(self, config: dict[str, Any], ctx: HostContext | None = None) -> None:
        super().__init__(config, ctx or HostContext.current())
        self.reply: Callable[[bytes], bytes] = config.get("reply", lambda _sent: b"")
        self.sent: list[bytes] = []
        self._rx = bytearray()
        self._open = False

    def open(self) -> None:
        self._open = True

    def close(self) -> None:
        self._open = False

    @property
    def is_open(self) -> bool:
        return self._open

    def send(self, data: bytes) -> None:
        self.sent.append(data)
        self._rx += self.reply(data)

    def feed(self, data: bytes) -> None:
        """Inject unsolicited bytes from the 'device'."""
        self._rx += data

    def receive(self, timeout: float) -> bytes:
        data, self._rx = bytes(self._rx), bytearray()
        return data


class MockRequestTransport(RequestTransport):
    """Request/response transport routed by ``routes: {(METHOD, path): Response | callable}``."""

    def __init__(self, config: dict[str, Any], ctx: HostContext | None = None) -> None:
        super().__init__(config, ctx or HostContext.current())
        self.routes: dict[tuple[str, str], Any] = dict(config.get("routes", {}))
        self.requests: list[tuple[str, str, bytes | None]] = []
        self._open = False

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
        retry: bool = True,
    ) -> Response:
        self.requests.append((method, path, body))
        handler = self.routes.get((method.upper(), path))
        if handler is None:
            return Response(404, b"not found")
        return handler(body) if callable(handler) else handler


class MockProtocol(DeviceProtocol):
    """Protocol returning ``binding["result"]`` and recording calls."""

    REQUIRES_TRANSPORT = "stream"

    def __init__(self, config: dict[str, Any] | None = None, ctx: HostContext | None = None) -> None:
        super().__init__(config or {}, ctx or HostContext.current())
        self.transport: Any = None
        self.calls: list[tuple[dict, dict]] = []

    def bind(self, transport: Any) -> None:
        self.transport = transport

    def call(
        self,
        binding: dict[str, Any],
        args: dict[str, Any],
        timeout: float | None = None,
        *,
        progress: TransferProgress | None = None,
    ) -> Any:
        self.calls.append((binding, args))
        return binding.get("result")


class MockUpdater(Updater):
    """Runs every phase instantly; ``fail_at: <phase>`` in config makes that phase fail."""

    def update(
        self, image: ImageInfo, device: Any, progress: ProgressCallback | None = None
    ) -> UpdateReport:
        fail_at = self.config.get("fail_at")
        durations: dict[str, float] = {}
        for phase in PHASES:
            if progress:
                progress(phase, 0.0, "start")
            if phase == fail_at:
                return UpdateReport(False, "old", None, durations, phase, f"simulated failure in {phase}")
            durations[phase] = 0.0
            if progress:
                progress(phase, 1.0, "done")
        return UpdateReport(True, "old", image.version, durations)

    def status(self, device: Any) -> dict[str, Any]:
        return {"version": "old"}


def mock_registry() -> Registry:
    reg = Registry()
    reg.register("backends", "mock", RecordingBackend)
    reg.register("transports", "mock-stream", MockStreamTransport)
    reg.register("transports", "mock-request", MockRequestTransport)
    reg.register("protocols", "mock", MockProtocol)
    reg.register("api_providers", "yaml", YamlApiProvider)
    reg.register("updaters", "mock", MockUpdater)
    return reg
