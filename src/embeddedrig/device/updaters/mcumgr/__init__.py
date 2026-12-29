"""Update of a device with MCUboot through MCUmgr's image commands (Zephyr's SMP server).

Capability parameters::

    update:
      driver: mcumgr
      interface: smp            # an interface with ``protocol: smp``
      image: signed_bin         # the build artifact: signed by imgtool (Zephyr: zephyr.signed.bin)
      image_number: 0           # which of MCUboot's images, for a device with several
      confirm: true             # keep the new image once it runs; false: leave it on trial
      confirm_after: 0          # seconds it has to run before that; 0: its first answer is enough
      chunk: 256                # bytes per upload request; default: what the device's buffer takes
      erase_timeout: 40         # seconds for the first request, which may erase the slot
      restart_timeout: 120      # seconds for the restart, in which MCUboot swaps the images

Phases: ``prepare`` reads the device's image list and buffer size; ``upload`` sends the image to the
free slot, from where the device says it is; ``verify`` finds the image in the list by its hash;
``activate`` marks it for a test boot and resets the device; ``reconnect`` waits until the device
runs it; ``check`` compares the version and confirms the image. Until then MCUboot goes back to the
old image at the next reset, so firmware that doesn't start or can't be reached undoes itself, and
``reconnect`` fails with that. With ``confirm_after`` so does firmware that crashes within that time,
and ``check`` fails.

The device identifies images by hash, so an update to the same version is told apart too. One that
runs already isn't sent again.
"""

from __future__ import annotations

import hashlib
import struct
import time
from typing import Any, NamedTuple

from embeddedrig.core.errors import (
    DeviceError,
    EmbeddedRigError,
    InvalidArgument,
    OperationTimeout,
    ResourceUnavailable,
)
from embeddedrig.core.host import HostContext
from embeddedrig.device.updaters.base import (
    PHASES,
    DeviceAccess,
    ImageInfo,
    ProgressCallback,
    Updater,
    UpdateReport,
)

_STATE = {"group": 1, "id": 0}
_BUFFER_SIZE = {"group": 0, "id": 6, "op": "read", "result": "$.buf_size"}
_RESET = {"group": 0, "id": 5, "op": "write"}
DEFAULT_BUFFER = 256  # for a device that doesn't tell: Zephyr's default is 384
FIRST_OVERHEAD, OVERHEAD = 96, 40  # of a request's buffer: framing, header, CBOR keys (first: hash, size)
MAX_LOST = 3  # times an upload starts over, as after a restart of the device
POLL_S = 0.5
STATUS_TIMEOUT_S = 2.0


class McubootImage(NamedTuple):
    version: str  # as the device writes it: 1.2.3, or 1.2.3.4 with a build number
    hash: str  # hex


class _PhaseFailed(Exception):
    pass


class McumgrUpdater(Updater):
    SETTINGS = frozenset({"image_number", "confirm", "confirm_after", "chunk", "erase_timeout", "restart_timeout"})

    def __init__(self, config: dict[str, Any], ctx: HostContext) -> None:
        super().__init__(config, ctx)
        self.number = int(config.get("image_number", 0))
        self.confirm = bool(config.get("confirm", True))
        self.confirm_after = float(config.get("confirm_after", 0))
        self.chunk = int(config["chunk"]) if config.get("chunk") else None
        self.erase_timeout = float(config.get("erase_timeout", 40))
        self.restart_timeout = float(config.get("restart_timeout", 120))

    def update(
        self, image: ImageInfo, device: DeviceAccess, progress: ProgressCallback | None = None
    ) -> UpdateReport:
        data = image.path.read_bytes()
        new = parse_image(data)
        if new is None:
            raise InvalidArgument(
                f"{image.path.name} is not an image for MCUboot: no header or no hash "
                "(imgtool's signed image is needed, for Zephyr zephyr.signed.bin)"
            )
        expected = image.version.replace("+", ".") if image.version else new.version
        durations: dict[str, float] = {}
        warnings: list[str] = []
        old = running = None
        phase = PHASES[0]
        started = time.monotonic()

        def enter(name: str) -> None:
            nonlocal phase, started
            if name != phase:
                durations[phase] = round(time.monotonic() - started, 3)
                _report(progress, phase, 1.0, f"{phase} done")
                phase, started = name, time.monotonic()
            _report(progress, phase, 0.0, phase)

        try:
            enter("prepare")
            slots = self._slots(device)
            active = _active(slots)
            old = active.get("version")
            if active.get("hash") == new.hash:
                running = old
                warnings.append("the device runs this image already: nothing was sent")
            else:
                buffer = 0 if self.chunk else self._buffer_size(device)
                enter("upload")
                self._upload(device, data, buffer, progress)
                enter("verify")
                if not any(slot.get("hash") == new.hash for slot in self._slots(device)):
                    raise _PhaseFailed("the device doesn't list the image it took: is it damaged?")
                enter("activate")
                self._activate(device, new)
                enter("reconnect")
                active = self._reconnect(device, new)
                running = active.get("version")
            enter("check")
            if running != expected:
                raise _PhaseFailed(f"the device runs {running}, expected {expected}")
            if not active.get("confirmed"):
                if self.confirm:
                    if self.confirm_after > 0:
                        active = self._watch(device, new, progress)
                        running = active.get("version")
                        if active.get("hash") != new.hash:
                            raise _PhaseFailed(
                                f"the new image ran, but restarted within {self.confirm_after:g} s: "
                                f"MCUboot went back to the old one ({running})"
                            )
                    self._write_state(device, {"confirm": True})
                else:
                    warnings.append("the new image is on trial: the next reset brings the old one back")
            durations[phase] = round(time.monotonic() - started, 3)
            _report(progress, phase, 1.0, f"{phase} done")
        except (_PhaseFailed, EmbeddedRigError) as err:
            try:
                state = self._slots(device, STATUS_TIMEOUT_S)
            except EmbeddedRigError:
                state = None
            return UpdateReport(False, old, running, durations, phase, str(err), expected, device_state=state)
        return UpdateReport(True, old, running, durations, expected_version=expected, warnings=warnings, proven=True)

    def image_version(self, data: bytes) -> str | None:
        image = parse_image(data)
        return image.version if image else None

    def status(self, device: DeviceAccess) -> dict[str, Any]:
        slots = self._slots(device)
        return {"version": _active(slots).get("version"), "state": slots}

    # -- steps -------------------------------------------------------------------------
    def _slots(self, device: DeviceAccess, timeout: float | None = None) -> list[dict[str, Any]]:
        """This image's slots: version, hash, and the flags that are set. With ``timeout`` the
        device is asked once only."""
        images = device.call({**_STATE, "op": "read", "result": "$.images", "retry": timeout is None}, {}, timeout)
        return [slot for slot in images if slot.get("image", 0) == self.number]

    def _write_state(self, device: DeviceAccess, data: dict[str, Any]) -> None:
        device.call({**_STATE, "op": "write", "retry": True, "data": data}, {})

    @staticmethod
    def _buffer_size(device: DeviceAccess) -> int:
        try:
            return int(device.call(_BUFFER_SIZE, {}))
        except DeviceError:
            return DEFAULT_BUFFER  # an optional command

    def _upload(self, device: DeviceAccess, data: bytes, buffer: int, progress: ProgressCallback | None) -> None:
        total, offset, stuck, lost = len(data), 0, 0, 0
        first = {"image": self.number, "len": total, "sha": hashlib.sha256(data).digest()}
        while offset < total:
            size = self.chunk or max(buffer - (OVERHEAD if offset else FIRST_OVERHEAD), 32)
            request = {"off": offset, "data": data[offset : offset + size], **({} if offset else first)}
            binding = {"group": 1, "id": 1, "op": "write", "retry": True, "data": request, "result": "$.off"}
            # the device says where to go on: further, or back after a lost request
            reached = int(device.call(binding, {}, None if offset else self.erase_timeout))
            stuck = 0 if reached > offset else stuck + 1
            if stuck > 5 or reached > total:
                raise _PhaseFailed(f"the device stays at {reached} of {total} bytes")
            if reached < offset:  # it starts over only if it forgot the upload
                lost += 1
                if lost > MAX_LOST:
                    raise _PhaseFailed(
                        f"the device lost the upload {lost} times, the last time after {offset} of {total} bytes: "
                        "does it keep restarting?"
                    )
            offset = reached
            _report(progress, "upload", offset / total, f"upload {offset // 1024}/{total // 1024} KiB received")

    def _activate(self, device: DeviceAccess, new: McubootImage) -> None:
        self._write_state(device, {"hash": bytes.fromhex(new.hash), "confirm": False})
        try:
            device.call(_RESET, {})
        except (OperationTimeout, ResourceUnavailable):
            pass  # it may be gone before its answer is out: ``reconnect`` sees whether it restarted

    def _reconnect(self, device: DeviceAccess, new: McubootImage) -> dict[str, Any]:
        """Wait until the device runs the new image; its slot."""
        deadline = time.monotonic() + self.restart_timeout
        old = None
        while time.monotonic() < deadline:
            try:
                slots = self._slots(device, STATUS_TIMEOUT_S)
                old = _active(slots)
            except EmbeddedRigError:
                time.sleep(POLL_S)
                continue
            if old.get("hash") == new.hash:
                return old
            if not any(slot.get("pending") for slot in slots):
                raise _PhaseFailed(
                    f"the device is back with the old image ({old.get('version')}): MCUboot refused the new one "
                    "(signed with another key?), or it ran and was reset before it could be confirmed"
                )
            time.sleep(POLL_S)
        raise _PhaseFailed(
            f"the device did not {'come back' if old is None else 'restart'} within {self.restart_timeout:g} s"
        )

    def _watch(self, device: DeviceAccess, new: McubootImage, progress: ProgressCallback | None) -> dict[str, Any]:
        """Let the new image run for ``confirm_after`` seconds. The slot that is active then, or
        earlier the old image's: a restart undoes the new one."""
        started = time.monotonic()
        while True:
            time.sleep(POLL_S)
            try:
                active = _active(self._slots(device, STATUS_TIMEOUT_S))
            except EmbeddedRigError:
                active = None  # busy, or it restarts: then MCUboot may need a while to swap the images
            ran = time.monotonic() - started
            if active and (active.get("hash") != new.hash or ran >= self.confirm_after):
                return active
            if ran >= self.confirm_after + self.restart_timeout:
                raise _PhaseFailed("the new image ran, but stopped answering: it is not confirmed")
            done = min(ran / self.confirm_after, 1.0)
            _report(progress, "check", done, f"the new image has to run for {self.confirm_after:g} s")


def parse_image(data: bytes) -> McubootImage | None:
    """Version and hash of an MCUboot image; ``None`` if it isn't one."""
    try:
        magic, _, header, protected, size, _ = struct.unpack_from("<IIHHII", data)
        if magic != 0x96F3B83D:
            return None
        major, minor, revision, build = struct.unpack_from("<BBHI", data, 20)
        at = header + size + protected  # behind the TLVs that the signature covers
        magic, length = struct.unpack_from("<HH", data, at)
        if magic != 0x6907:
            return None
        end, at = at + length, at + 4
        while at < end:
            kind, length = struct.unpack_from("<HH", data, at)
            if kind in (0x10, 0x11, 0x12):  # SHA-256, -384, -512 of header and code
                version = f"{major}.{minor}.{revision}" + (f".{build}" if build else "")
                return McubootImage(version, data[at + 4 : at + 4 + length].hex())
            at += 4 + length
    except struct.error:
        pass  # too short
    return None


def _active(slots: list[dict[str, Any]]) -> dict[str, Any]:
    return next((slot for slot in slots if slot.get("active")), {})


def _report(progress: ProgressCallback | None, phase: str, fraction: float, message: str) -> None:
    if progress is not None:
        progress(phase, fraction, message)
