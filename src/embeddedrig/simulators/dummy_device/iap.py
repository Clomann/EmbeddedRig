"""In-application update over REST, shaped like the CAN sniffer firmware's IAP endpoints.

``GET /iap/prepare``, ``POST /iap/upload`` (the image is the body), ``GET /iap/status`` and
``GET /iap/apply``, with the sniffer's field names and refusal reasons. Simplified: the image
is checked while it arrives, and its format is the dummy image format, not MCUboot. While the
device is in ``measure`` mode (the sniffer's "logger running") prepare and apply are refused.
After a successful apply the old firmware answers for a moment, then the device goes down
and boots the new image.
"""

from __future__ import annotations

import threading
from typing import Any

from embeddedrig.simulators.dummy_device.device import DummyDevice
from embeddedrig.simulators.dummy_device.image import parse_image

# After apply the device still answers briefly (it sends its reply, then reboots), then stays
# down long enough for a client to notice.
RUNS_ON_S = 0.1
DOWN_S = 0.3


class Iap:
    def __init__(self, device: DummyDevice) -> None:
        self.device = device
        self._clear()

    def _clear(self) -> None:
        self.image: bytes | None = None
        self.upload_state = "idle"  # idle | in_progress | ready | error
        self.verify_state = "idle"  # idle | verified | error
        self.error_reason = "none"  # none | incomplete | verify
        self.received = self.total = 0

    def prepare(self) -> dict[str, Any]:
        if self.device.mode == "measure":
            return {"ok": False, "reason": "logger_running"}
        self._clear()
        return {"ok": True, "reason": "slot_erased"}

    def receiving(self, received: int, total: int) -> None:
        """An upload is arriving; ``received`` bytes of ``total`` are in."""
        if received == 0:
            self._clear()
        self.upload_state, self.received, self.total = "in_progress", received, total

    def upload(self, data: bytes, total: int) -> None:
        """The upload ended with ``data`` (shorter than ``total`` if the connection dropped)."""
        self._clear()
        self.received, self.total = len(data), total
        if len(data) < total:
            self.upload_state, self.error_reason = "error", "incomplete"
            return
        self.upload_state = "ready"
        try:
            parse_image(data)
        except ValueError:
            self.verify_state, self.error_reason = "error", "verify"
            return
        self.image, self.verify_state = data, "verified"

    def status(self) -> dict[str, Any]:
        return {
            "logger_active": self.device.mode == "measure",
            "upload_state": self.upload_state,
            "upload_received": self.received,
            "upload_total": self.total,
            "verify_state": self.verify_state,
            "verified": self.image is not None,
            "apply_ready": self.image is not None,
            "error_reason": self.error_reason,
        }

    def apply(self) -> dict[str, Any]:
        if self.device.mode == "measure":
            return {"ok": False, "reason": "logger_running"}
        if self.image is None:
            return {"ok": False, "reason": "image_not_verified"}
        image = self.image
        self._clear()
        threading.Thread(target=self._install, args=(image,), daemon=True).start()
        return {"ok": True, "reason": "reboot_requested"}

    def _install(self, image: bytes) -> None:
        threading.Event().wait(RUNS_ON_S)
        self.device.halt()
        threading.Event().wait(DOWN_S)
        self.device.flash(image)
        self.device.reset("hard")
