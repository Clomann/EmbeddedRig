"""SMP, the protocol of MCUmgr (Zephyr, MCUboot, Mynewt), over a serial line.

Interface parameters::

    smp: { transport: serial, resource: uart-smp, protocol: smp,
           timeout: 2.5,          # seconds to wait for an answer
           retries: 2,            # how often a request without an answer is sent again
           line_length: 127 }     # longest line the device takes (Zephyr: CONFIG_UART_MCUMGR_RX_BUF_SIZE - 1)

Binding keys: the command's group and number, whether it reads or writes, its CBOR map, and where
the result is in the answer (default: all of it)::

    { group: 0, id: 0, op: write, data: { d: "{text}" }, result: $.r }        # OS management: echo
    { group: 9, id: 0, op: write, data: { argv: "{argv}" }, result: $.o }     # a shell command

``data`` takes ``{arg}`` and ``{arg?}`` as other protocols do. Byte strings in an answer come as
hex text. Reads are repeated when their answer is lost, writes only with ``retry: true``.
Everything on the line that isn't an SMP frame, such as log output, is skipped.

Needs ``smp`` (``pip install 'embeddedrig[mcumgr]'``).
"""

from __future__ import annotations

import threading
import time
from typing import Any

from embeddedrig.core.errors import (
    ConfigError,
    ConnectionLost,
    DeviceError,
    OperationTimeout,
    UnreadableAnswer,
)
from embeddedrig.core.host import HostContext
from embeddedrig.device.protocols.base import DeviceProtocol
from embeddedrig.device.protocols.templates import extract, fill
from embeddedrig.device.transports.base import StreamTransport, TransferProgress

_START, _CONTINUE = b"\x06\x09", b"\x04\x14"  # how a line of a frame begins
_MAX_LINE = 4096
_HEADER = 8  # operation and version, flags, length (2), group (2), sequence, command


class SmpProtocol(DeviceProtocol):
    REQUIRES_TRANSPORT = "stream"
    SETTINGS = frozenset({"timeout", "retries", "line_length"})

    def __init__(self, config: dict[str, Any], ctx: HostContext) -> None:
        super().__init__(config, ctx)
        self.timeout = float(config.get("timeout", 2.5))
        self.retries = int(config.get("retries", 2))
        self.line_length = int(config.get("line_length", 127))
        self._sequence = 0
        self._lock = threading.Lock()

    @classmethod
    def check_available(cls, ctx: HostContext, config: dict[str, Any]) -> str | None:
        try:
            import smp.packet  # noqa: F401
        except ImportError:
            return "smp not installed (pip install 'embeddedrig[mcumgr]')"
        return None

    def bind(self, transport: StreamTransport) -> None:
        self.transport = transport

    def call(
        self,
        binding: dict[str, Any],
        args: dict[str, Any],
        timeout: float | None = None,
        *,
        progress: TransferProgress | None = None,
    ) -> Any:
        op = binding.get("op", "read")
        if op not in ("read", "write") or "group" not in binding or "id" not in binding:
            raise ConfigError(f"smp: a binding needs group, id and op (read or write), got {binding!r}")
        group, command = int(binding["group"]), int(binding["id"])
        data = fill(binding.get("data") or {}, args)
        what = f"SMP {op} of group {group}, command {command}"
        attempts = 1 + (self.retries if binding.get("retry", op == "read") else 0)
        with self._lock:
            for _ in range(attempts):
                answer = self._exchange(op, group, command, data, timeout or self.timeout, what)
                if answer is not None:
                    break
            else:
                raise OperationTimeout(
                    f"{what}: no answer within {timeout or self.timeout:g} s"
                    + (f" ({attempts} attempts)" if attempts > 1 else "")
                )
        error = _error(answer)
        if error:
            raise DeviceError(f"{what} refused: {error}", device_code=error, reply=_plain(answer))
        return extract(_plain(answer), binding.get("result"))

    # -- frames ------------------------------------------------------------------------
    def _exchange(self, op: str, group: int, command: int, data: Any, timeout: float, what: str) -> Any:
        """Send one request and wait for its answer; ``None`` if none came."""
        import cbor2
        from smp.packet import encode

        self._sequence = (self._sequence + 1) % 256
        payload = cbor2.dumps(data)
        code = {"read": 0, "write": 2}[op]
        header = bytes([code | 1 << 3, 0, *len(payload).to_bytes(2), *group.to_bytes(2), self._sequence, command])
        try:
            if not self.transport.is_open:
                self.transport.open()  # a USB port that went away with the device's restart
            while self.transport.receive(0):
                pass  # an answer nobody waits for any more
            for line in encode(header + payload, self.line_length):
                self.transport.send(line)
            wanted = bytes([code + 1]), header[4:8]
            frames = _Frames()
            deadline = time.monotonic() + timeout
            while (left := deadline - time.monotonic()) > 0:
                for frame in frames.feed(self.transport.receive(min(left, 0.1))):
                    if (bytes([frame[0] & 0b111]), frame[4:8]) == wanted:  # not a late one
                        return self._decode(frame, what)
        except OSError as exc:  # pyserial's errors too
            self.transport.close()
            raise ConnectionLost(f"{what}: the serial port failed: {exc}", sent=True) from exc
        return None

    @staticmethod
    def _decode(frame: bytes, what: str) -> dict[str, Any]:
        import cbor2

        try:
            answer = cbor2.loads(frame[_HEADER:]) if len(frame) > _HEADER else {}
        except (cbor2.CBORDecodeError, ValueError) as exc:
            raise UnreadableAnswer(f"{what}: the answer is not CBOR: {exc}", body=frame[_HEADER:].hex()) from exc
        if not isinstance(answer, dict):
            raise UnreadableAnswer(f"{what}: the answer is not a map: {answer!r}")
        return answer


class _Frames:
    """Finds SMP frames in what comes over the line; damaged ones and other text are dropped."""

    def __init__(self) -> None:
        self._line = b""
        self._decoder: Any = None

    def feed(self, data: bytes) -> list[bytes]:
        *lines, self._line = (self._line + data).split(b"\n")
        self._line = self._line[-_MAX_LINE:]
        return [frame for line in lines if (frame := self._add(line)) is not None]

    def _add(self, line: bytes) -> bytes | None:
        from smp.exceptions import SMPException
        from smp.packet import decode

        line = line.rstrip(b"\r")
        if (at := line.find(_START)) >= 0:  # a shell prompt may stand before it
            self._decoder = decode()
            next(self._decoder)
        elif self._decoder is None or (at := line.find(_CONTINUE)) < 0:
            return None
        try:
            self._decoder.send(line[at:] + b"\n")
        except StopIteration as done:
            self._decoder = None
            return done.value if len(done.value) >= _HEADER else None
        except (SMPException, ValueError, LookupError, ArithmeticError):
            self._decoder = None
        return None


def _error(answer: dict[str, Any]) -> str | None:
    """What an answer's error code means: ``{"rc": 8}``, or SMP version 2's ``{"err": {...}}``."""
    from smp.error import MGMT_ERR
    from smp.image_management import IMG_MGMT_ERR

    names: Any = MGMT_ERR
    code, group = answer.get("rc", 0), None
    if isinstance(answer.get("err"), dict):
        code, group = answer["err"].get("rc", 0), answer["err"].get("group")
        names = IMG_MGMT_ERR if group == 1 else None
    if not code:
        return None
    try:
        name = names(code).name if names else f"error {code} of group {group}"
    except ValueError:
        name = f"error {code}"
    return f"{name} ({answer['rsn']})" if answer.get("rsn") else name


def _plain(value: Any) -> Any:
    if isinstance(value, bytes):
        return value.hex()
    if isinstance(value, dict):
        return {str(k): _plain(v) for k, v in value.items()}
    return [_plain(v) for v in value] if isinstance(value, list | tuple) else value
