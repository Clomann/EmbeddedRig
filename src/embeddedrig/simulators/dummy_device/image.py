"""Dummy firmware image format, made by the dummy target's build and booted by the simulator.

Layout: ``MAGIC`` (8 bytes), header length (4 bytes, little endian), JSON header
``{"version", "size", "crc32"}``, then ``size`` bytes of payload. The CRC covers the payload.
"""

from __future__ import annotations

import json
import random
import re
import struct
import zlib
from dataclasses import dataclass

MAGIC = b"DUMMYFW\x00"
VERSION_RE = re.compile(r"^\d+\.\d+\.\d+([-+.][0-9A-Za-z.-]+)?$")


@dataclass(frozen=True)
class ImageInfo:
    version: str
    size: int
    crc32: int


def build_image(version: str, size: int = 16 * 1024) -> bytes:
    """Build a valid image. The payload is deterministic per version and size."""
    if not VERSION_RE.match(version):
        raise ValueError(f"invalid version {version!r} (expected e.g. 1.2.3)")
    payload = random.Random(f"{version}/{size}").randbytes(size)
    header = json.dumps(
        {"version": version, "size": size, "crc32": zlib.crc32(payload)}, sort_keys=True
    ).encode()
    return MAGIC + struct.pack("<I", len(header)) + header + payload


def parse_image(data: bytes) -> ImageInfo:
    """Validate an image; raise ``ValueError`` with a reason a bootloader would print."""
    if not data or set(data) == {0xFF}:
        raise ValueError("flash erased")
    if not data.startswith(MAGIC):
        raise ValueError("bad magic")
    try:
        (hlen,) = struct.unpack_from("<I", data, len(MAGIC))
        start = len(MAGIC) + 4
        header = json.loads(data[start : start + hlen])
        version, size, crc = str(header["version"]), int(header["size"]), int(header["crc32"])
    except (struct.error, ValueError, KeyError, TypeError):
        raise ValueError("bad header") from None
    payload = data[start + hlen :]
    if len(payload) != size:
        raise ValueError(f"size mismatch ({len(payload)} != {size})")
    if zlib.crc32(payload) != crc:
        raise ValueError("crc mismatch")
    return ImageInfo(version, size, crc)
