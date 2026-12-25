"""python-can backend: a CAN interface that `python-can <https://python-can.readthedocs.io>`_ opens.

Bench resource::

    can0: { type: can_interface, backend: python-can, interface: socketcan, channel: can0 }
    can1: { type: can_interface, backend: python-can, interface: pcan, channel: PCAN_USBBUS1, bitrate: 500000,
            fd: true, data_bitrate: 2000000 }

``interface`` and ``channel`` are python-can's; every other key goes to ``can.Bus`` as it is
(``bitrate``, ``fd``, ``receive_own_messages``, ...), except ``buffer``: how many frames to keep
(default 200 000). SocketCAN takes its bit rate from the network interface
(``ip link set can0 up type can bitrate 500000``), not from here.

The bus is opened at the first operation and listens until the lease ends.
"""

from __future__ import annotations

import errno
import os
import threading
import time
from collections import deque
from itertools import islice
from typing import Any

from embeddedrig.bench.backends.base import Backend
from embeddedrig.bench.capabilities.can import CanBus, CanChunk, CanFrame, FrameFilter
from embeddedrig.core.errors import ExpectMismatch, ResourceUnavailable
from embeddedrig.core.host import HostContext

_SEND_TIMEOUT = 1.0  # for room in the controller's queue
_TAIL = 10


class PythonCanBackend(Backend, CanBus):
    PROVIDES = frozenset({"can"})
    RESOURCE_TYPES = frozenset({"can_interface"})

    def __init__(self, config: dict[str, Any], ctx: HostContext) -> None:
        super().__init__(config, ctx)
        import can

        params = _params(config)
        limit = int(params.pop("buffer", 200_000))
        self.name = f"{params.get('interface')} {params.get('channel')}"
        try:
            self._bus = can.ThreadSafeBus(**params)
        except (can.CanError, OSError, ValueError, TypeError, ImportError) as exc:
            raise ResourceUnavailable(f"cannot open CAN {self.name}: {exc}") from exc
        self._frames: deque[CanFrame] = deque(maxlen=limit)
        self._end = 0  # frames received so far
        self._errors = 0
        self._error: str | None = None
        self._cond = threading.Condition()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._read_loop, daemon=True, name=f"can {self.name}")
        self._thread.start()

    @classmethod
    def check_available(cls, ctx: HostContext, config: dict[str, Any]) -> str | None:
        try:
            import can
        except ImportError:
            return "python-can is not installed (pip install embeddedrig[can])"
        if config.get("resource") is None:
            return None  # nothing to check before a resource is known
        params = _params(config)
        if params.get("interface") not in can.VALID_INTERFACES:
            return f"unknown interface '{params.get('interface')}' (python-can has: {', '.join(sorted(can.VALID_INTERFACES))})"
        if params["interface"] == "socketcan" and not os.path.exists(f"/sys/class/net/{params.get('channel')}"):
            return f"no network interface '{params.get('channel')}' on this host"
        return None

    # -- CanBus ------------------------------------------------------------------------
    def send(self, frame: CanFrame) -> None:
        import can

        self._raise_if_broken()
        message = can.Message(
            arbitration_id=frame.id, data=frame.data, is_extended_id=frame.extended, is_remote_frame=frame.remote,
            is_fd=frame.fd, bitrate_switch=frame.bitrate_switch,
        )
        deadline = time.monotonic() + _SEND_TIMEOUT
        while True:
            try:
                return self._bus.send(message, timeout=_SEND_TIMEOUT)
            except (can.CanError, OSError, ValueError) as exc:
                # SocketCAN reports a full queue as an error instead of waiting
                full = getattr(exc, "error_code", None) == errno.ENOBUFS
                if not full or time.monotonic() > deadline:
                    hint = "is another node on the bus to acknowledge frames?" if full else None
                    raise ResourceUnavailable(f"CAN {self.name} didn't take {frame}: {exc}", hint=hint) from exc
                time.sleep(0.0005)

    def read(self, since: int | None = None) -> CanChunk:
        with self._cond:
            self._raise_if_broken()
            base = self._end - len(self._frames)
            start = base if since is None else min(max(since, base), self._end)
            dropped = max(0, base - since) if since is not None else 0
            return CanChunk(list(islice(self._frames, start - base, None)), start, self._end, dropped, self._errors)

    @property
    def cursor(self) -> int:
        with self._cond:
            return self._end

    def expect(self, wanted: FrameFilter, timeout: float, since: int) -> tuple[CanFrame, int]:
        deadline = time.monotonic() + timeout
        position = since
        with self._cond:
            while True:
                base = self._end - len(self._frames)
                position = max(position, base)
                for frame in islice(self._frames, position - base, None):
                    position += 1
                    if wanted.matches(frame):
                        return frame, position
                self._raise_if_broken()
                left = deadline - time.monotonic()
                if left <= 0:
                    seen = self._end - max(since, base)
                    raise ExpectMismatch(
                        f"no frame {wanted.pattern} within {timeout:g} s ({seen} other frame(s))",
                        pattern=wanted.pattern, since=since, tail=[str(f) for f in list(self._frames)[-min(seen, _TAIL):]] if seen else [],
                    )
                self._cond.wait(left)

    def close(self) -> None:
        self._stop.set()
        self._thread.join(timeout=1)
        self._bus.shutdown()

    # -- reader ------------------------------------------------------------------------
    def _raise_if_broken(self) -> None:
        if self._error:
            raise ResourceUnavailable(f"CAN {self.name} failed: {self._error}")

    def _read_loop(self) -> None:
        import can

        while not self._stop.is_set():
            try:
                message = self._bus.recv(0.05)
            except (can.CanError, OSError) as exc:
                with self._cond:
                    self._error = str(exc) or type(exc).__name__
                    self._cond.notify_all()
                return
            if message is None:
                continue
            with self._cond:
                if message.is_error_frame:
                    self._errors += 1
                    continue
                self._frames.append(CanFrame(
                    message.arbitration_id, bytes(message.data), message.is_extended_id, message.is_remote_frame,
                    message.is_fd, message.bitrate_switch, message.timestamp,
                ))
                self._end += 1
                self._cond.notify_all()


def _params(config: dict[str, Any]) -> dict[str, Any]:
    """What ``can.Bus`` gets: the bench resource's keys, over them the capability's."""
    resource = {k: v for k, v in (config.get("resource") or {}).items() if k not in ("type", "backend", "power")}
    return {**resource, **{k: v for k, v in config.items() if k not in ("resource", "board")}}
