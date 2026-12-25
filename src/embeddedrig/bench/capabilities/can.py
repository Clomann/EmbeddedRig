"""CAN bus interface (send, cursor-based read, wait for a frame), and frames as text.

A frame is written as in can-utils' ``cansend``: ``123#DEADBEEF`` (11-bit identifier, 3 hex digits),
``18DB33F1#0201`` (29-bit, 8 digits), ``123#R`` (remote request), ``123##1DEADBEEF`` (CAN FD; the digit
after ``##`` holds the flags, 1: bit rate switch).

Frames are buffered in the background; readers pass the cursor they got last time, so no
frame is lost between calls.
"""

from __future__ import annotations

import re
from abc import ABC, abstractmethod
from dataclasses import dataclass

from embeddedrig.core.errors import InvalidArgument

_FD_LENGTHS = frozenset({*range(9), 12, 16, 20, 24, 32, 48, 64})
_FRAME = re.compile(r"(?P<id>[0-9A-F]{3}|[0-9A-F]{8})(?:##(?P<flags>[0-9A-F])|#)(?P<data>R[0-8]?|(?:[0-9A-F]{2})*)")
_PATTERN = re.compile(r"(?P<id>[0-9A-F?]{3}|[0-9A-F?]{8})(?:#(?P<data>R|[0-9A-F?]*\*?))?")
_BRS = 1


@dataclass(frozen=True)
class CanFrame:
    id: int
    data: bytes = b""
    extended: bool = False
    remote: bool = False
    fd: bool = False
    bitrate_switch: bool = False
    t: float = 0.0  # received at, in seconds since the epoch

    @property
    def id_text(self) -> str:
        return f"{self.id:08X}" if self.extended else f"{self.id:03X}"

    def __str__(self) -> str:
        if self.remote:
            return f"{self.id_text}#R"
        sep = f"##{_BRS if self.bitrate_switch else 0}" if self.fd else "#"
        return f"{self.id_text}{sep}{self.data.hex().upper()}"


def parse_frame(text: str) -> CanFrame:
    m = _FRAME.fullmatch(_plain(text))
    if m is None:
        raise InvalidArgument(f"'{text}' is no CAN frame", hint="like cansend: 123#DEADBEEF, 18DB33F1#0201, 123##1AABB")
    identifier, flags, data = int(m["id"], 16), m["flags"], m["data"]
    extended = len(m["id"]) == 8
    if identifier > (0x1FFFFFFF if extended else 0x7FF):
        raise InvalidArgument(f"'{text}': the identifier has more than {29 if extended else 11} bits")
    remote = data.startswith("R")
    if remote and flags is not None:
        raise InvalidArgument(f"'{text}': CAN FD has no remote frames")
    payload = b"" if remote else bytes.fromhex(data)
    if len(payload) not in (_FD_LENGTHS if flags is not None else range(9)):
        raise InvalidArgument(f"'{text}': {len(payload)} byte(s) don't fit a {'CAN FD' if flags else 'classic'} frame")
    return CanFrame(identifier, payload, extended, remote, flags is not None, bool(int(flags or "0", 16) & _BRS))


class FrameFilter:
    """Which frames a pattern means: ``7E8`` (any data), ``7E8#0162??`` (``?``: any hex digit),
    ``7E8#0162*`` (``*``: any further data), ``7E8#`` (no data), ``7E8#R`` (a remote frame). Classic and FD
    frames match alike."""

    def __init__(self, pattern: str) -> None:
        m = _PATTERN.fullmatch(_plain(pattern))
        if m is None:
            raise InvalidArgument(f"'{pattern}' is no CAN frame pattern", hint="e.g. 7E8, 7E8#0162?? or 7E8#0162*")
        self.pattern, self.remote = pattern, m["data"] == "R"
        self._id = re.compile(m["id"].replace("?", "."))
        data = ".*" if m["data"] is None else m["data"].replace("?", ".").replace("*", ".*")
        self._data = re.compile(data)
        self._any = m["data"] is None

    def matches(self, frame: CanFrame) -> bool:
        if not self._id.fullmatch(frame.id_text):
            return False
        if self._any or self.remote or frame.remote:
            return self._any or self.remote == frame.remote
        return self._data.fullmatch(frame.data.hex().upper()) is not None


def _plain(text: str) -> str:
    return text.strip().replace(".", "").replace(" ", "").upper()


@dataclass(frozen=True)
class CanChunk:
    frames: list[CanFrame]
    start: int  # cursor of the first frame
    end: int  # cursor to pass as ``since`` next time
    dropped: int = 0  # frames lost because the buffer overflowed
    errors: int = 0  # error frames received since the bus was opened


class CanBus(ABC):
    @abstractmethod
    def send(self, frame: CanFrame) -> None:
        """Hand one frame to the controller, waiting for room in its queue."""

    @abstractmethod
    def read(self, since: int | None = None) -> CanChunk:
        """Frames received after cursor ``since`` (``None``: everything still buffered)."""

    @abstractmethod
    def expect(self, wanted: FrameFilter, timeout: float, since: int) -> tuple[CanFrame, int]:
        """Wait for a frame after ``since``; it and the cursor after it. Raises
        ``ExpectMismatch`` with the last frames on timeout."""

    @property
    @abstractmethod
    def cursor(self) -> int:
        """Cursor after the last frame received so far."""
