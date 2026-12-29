"""Declarative updater: each phase is a request on a device interface or a device API
operation, configured in the target profile::

    update:
      driver: step-updater
      interface: rest                   # default: the target's default interface
      image: image_bin                  # build artifact used when no image is given
      image_check:                      # checked before anything is sent
        - { offset: 0, hex: "3db8f396" }                # bytes the image must contain
        - { size: 393216, hint: "the update image is *-signed-encrypted-padded.bin" }
      image_version: '"app_version":"([^"%]+)"'        # where the image names its version
      status: { method: GET, path: /iap/status, reason: $.error_reason }   # the device's update state
      phases:
        prepare:   { method: GET, path: /iap/prepare, expect: { $.ok: true }, reason: $.reason }
        upload:    { method: POST, path: /iap/upload, body: "{image}", timeout: 120,
                     progress: { poll: { method: GET, path: /iap/status },
                                 done: $.upload_received, total: $.upload_total } }
        verify:    { method: GET, path: /iap/status, until: { $.apply_ready: true },
                     fail_if: [ { $.upload_state: error }, { $.verify_state: error } ],
                     reason: $.error_reason, progress: { done: $.verify_processed, total: $.verify_total },
                     interval: 0.5, timeout: 60 }
        activate:  { method: GET, path: /iap/apply, expect: { $.ok: true }, reason: $.reason }
        reconnect: { op: get_status, down_first: true, uptime: $.uptime_s, interval: 1, timeout: 90 }
        check:     { op: get_version, version: $.fw }

Every entry of ``image_check`` must hold: ``hex`` (at ``offset``, default 0), ``size`` (the exact
size in bytes) and ``multiple_of`` (of which the size is a multiple), one or several per entry.
``hint`` says which image is meant and is quoted when the entry fails.

A phase without an entry is skipped. A step is a binding for the interface's protocol, or
``op`` (with ``args``) for a device API operation. Templates get ``{image}`` (the bytes),
``{size}``, ``{crc32}``, ``{version}`` and ``{name}``. ``timeout`` is the request's timeout,
or the whole wait for steps that poll.

Progress of a step comes from the device where it can tell: ``progress`` names the paths of
its ``done`` and ``total`` counters, in the step's own result or, with ``poll``, in a second
request that runs every ``interval`` seconds while the step's request is under way (e.g. the
bytes of an upload the device has taken in). Without that, an upload reports the bytes sent,
which run ahead of the device by what the connection buffers.

Conditions (``expect``, ``until``, ``fail_if``) map result paths to values and hold when all
of them match; a list of conditions holds when any does. ``reason`` is the path to the
device's own explanation, quoted when the step fails. A step with ``until`` is repeated every
``interval`` seconds until it holds, or fails when ``fail_if`` holds. A step with none of these
keys and no ``version`` needs nothing from the answer: a success status is enough, whatever the
body is (e.g. an upload form's redirect to a web page).

``status`` reads the update state for ``update_status``. When a phase fails it is asked too, as
the device may say there why, e.g. why it closed the connection during the upload: the error
quotes the value at ``status``'s ``reason`` path (default: the failed step's) and carries the
whole answer.

Without a version from the caller, ``image_version`` (a regular expression; its first group,
else the whole match) finds the expected version in the image itself; an image where it isn't
found (e.g. an encrypted one) is updated without the comparison.

``reconnect`` repeats its step until it succeeds again; ``down_first`` first waits until the
device stops answering, so the old firmware can't pass for the new one. A restart can be quicker
than the poll, e.g. a bootloader that rejects the image and boots the old one: with ``uptime``,
the path of the device's uptime in the step's result, the step runs before ``activate`` too, and
a lower uptime afterwards counts as the restart. It waits there (up to ``UPTIME_WAIT_S``) until
the uptime is at least ``UPTIME_FLOOR``, more than a device can have when it first answers after
the restart: a request sent while it was down may be answered only seconds after the boot (TCP
sends it again after 1 and 3 s), and Renode's clock can run several times too fast then.

A device may restart before its answer to ``activate`` is out. With ``down_first``, an answer
that is lost after the request went out doesn't fail the update: ``reconnect`` and ``check``
decide. By the time the lost answer is given up the restart may be over already, so
``down_first`` then waits no longer than ``RESTART_WAIT_S`` after the request for the device to
go down. A short ``timeout`` of ``activate`` lets it see the restart, and finish sooner.

``check`` reads the version at path ``version`` before and after the update and compares it with
the expected one.
"""

from __future__ import annotations

import re
import threading
import time
from typing import Any

from embeddedrig.core.errors import (
    ConfigError,
    ConnectionLost,
    DeviceError,
    EmbeddedRigError,
    InvalidArgument,
    UnreadableAnswer,
)
from embeddedrig.core.host import HostContext
from embeddedrig.device.protocols.templates import fill, select
from embeddedrig.device.transports.base import TransferProgress
from embeddedrig.device.updaters.base import (
    PHASES,
    DeviceAccess,
    ImageInfo,
    ProgressCallback,
    Updater,
    UpdateReport,
)

_CONTROL = frozenset(
    {"op", "args", "expect", "until", "fail_if", "reason", "progress", "interval", "timeout", "down_first", "uptime",
     "version"}
)
_NEEDS_ANSWER = frozenset({"expect", "until", "fail_if", "reason", "version"})
_MISSING = object()
_DOWN = object()  # the device didn't answer
UPTIME_FLOOR = 10  # the uptime a restart goes down from, at least
UPTIME_WAIT_S = 30.0  # the longest wait for it before activate
STATUS_TIMEOUT_S = 3.0  # for the update state after a failure
RESTART_WAIT_S = 10.0  # after activate without an answer: the longest wait for the device to go down


class _PhaseFailed(Exception):
    pass


class StepUpdater(Updater):
    SETTINGS = frozenset({"phases", "image_version", "image_check", "status"})

    def __init__(self, config: dict[str, Any], ctx: HostContext) -> None:
        super().__init__(config, ctx)
        self.phases: dict[str, dict[str, Any]] = dict(config.get("phases") or {})
        unknown = sorted(set(self.phases) - set(PHASES))
        if unknown:
            raise ConfigError(f"step-updater: unknown phase(s) {', '.join(unknown)}", phases=list(PHASES))
        try:
            pattern = config.get("image_version")
            self._version_pattern = re.compile(str(pattern).encode()) if pattern else None
        except re.error as exc:
            raise ConfigError(f"step-updater: image_version is not a regular expression: {exc}") from None

    def update(
        self, image: ImageInfo, device: DeviceAccess, progress: ProgressCallback | None = None
    ) -> UpdateReport:
        data = image.path.read_bytes()
        self._check_image(image, data)
        expected = image.version or self.image_version(data)
        args = {"image": data, "size": image.size, "crc32": image.crc32, "version": expected, "name": image.path.name}
        durations: dict[str, float] = {}
        restarted = True
        unanswered: float | None = None  # when activate was sent, if its answer was lost
        old = new = uptime = None
        phase = PHASES[0]
        reconnect = self.phases.get("reconnect") or {}
        # the uptime before the restart, to see one the reconnect's polls miss
        restart_after = "activate" if "activate" in self.phases else next(iter(self.phases), None)
        try:
            if "check" in self.phases:
                old = self._version(device, self.phases["check"], args)
            for phase in PHASES:
                step = self.phases.get(phase)
                if step is None:
                    continue
                started = time.monotonic()
                _report(progress, phase, 0.0, phase)
                if phase == restart_after and reconnect.get("uptime"):
                    uptime = self._uptime_before_restart(device, reconnect, args)
                if phase == "reconnect":
                    restarted = self._reconnect(device, step, args, uptime, unanswered)
                elif phase == "check":
                    new = self._version(device, step, args)
                    if expected is not None and new != expected:
                        raise _PhaseFailed(f"the device runs {new}, expected {expected}")
                elif "until" in step:
                    self._poll(device, phase, step, args, progress)
                elif phase == "activate" and reconnect.get("down_first"):
                    if not self._activate(device, step, args, progress):
                        unanswered = started
                else:
                    self._expect(phase, step, self._once(device, phase, step, args, progress), args)
                durations[phase] = round(time.monotonic() - started, 3)
                _report(progress, phase, 1.0, f"{phase} done")
        except (_PhaseFailed, EmbeddedRigError) as err:
            detail = f"{err} (activate got no answer)" if unanswered is not None else str(err)
            state = self._state(device, STATUS_TIMEOUT_S)
            reason = _reason(state, {**self.phases.get(phase, {}), **(self.config.get("status") or {})})
            if reason and not detail.endswith(reason):
                detail += f"; the device reports{reason}"
            return UpdateReport(False, old, new, durations, phase, detail, expected, device_state=state)
        warnings = []
        if not restarted and (new is None or new == old):  # another version proves the restart
            warnings.append("activate got no answer, and nothing shows that the device restarted")
        return UpdateReport(True, old, new, durations, expected_version=expected, warnings=warnings)

    def image_version(self, data: bytes) -> str | None:
        match = self._version_pattern.search(data) if self._version_pattern else None
        if match is None:
            return None
        return (match.group(1) if match.groups() else match.group(0)).decode(errors="replace")

    def status(self, device: DeviceAccess) -> dict[str, Any]:
        out: dict[str, Any] = {}
        if "check" in self.phases:
            out["version"] = self._version(device, self.phases["check"], {})
        if self.config.get("status"):
            out["state"] = self._call(device, dict(self.config["status"]), {})
        return out

    def _state(self, device: DeviceAccess, timeout: float) -> Any:
        """The update state the device reports; ``None`` if it doesn't answer."""
        try:
            return self._call(device, dict(self.config["status"]), {}, timeout) if self.config.get("status") else None
        except EmbeddedRigError:
            return None

    # -- steps -------------------------------------------------------------------------
    def _call(
        self,
        device: DeviceAccess,
        step: dict[str, Any],
        args: dict[str, Any],
        timeout: float | None = None,
        sent: TransferProgress | None = None,
    ) -> Any:
        if "op" in step:
            return device.operation(str(step["op"]), fill(step.get("args") or {}, args))
        binding = {k: v for k, v in step.items() if k not in _CONTROL}
        return device.call(binding, args, timeout, progress=sent)

    def _once(
        self,
        device: DeviceAccess,
        phase: str,
        step: dict[str, Any],
        args: dict[str, Any],
        progress: ProgressCallback | None,
    ) -> Any:
        percent = 0

        def sent(done: int, total: int) -> None:
            nonlocal percent
            if total and done * 100 // total > percent:
                percent = done * 100 // total
                _report(progress, phase, done / total, f"{phase} {done // 1024}/{total // 1024} KiB sent")

        spec = step.get("progress")
        stop, watcher = threading.Event(), None
        if isinstance(spec, dict) and spec.get("poll"):
            watcher = threading.Thread(
                target=self._watch, args=(device, phase, spec, args, progress, stop), daemon=True, name="update-progress"
            )
            watcher.start()
        timeout = step.get("timeout")
        try:
            return self._call(
                device, step, args, float(timeout) if timeout is not None else None, None if watcher else sent
            )
        except UnreadableAnswer:
            if _NEEDS_ANSWER & set(step):
                raise
            return None  # the device did it; what it says doesn't matter
        finally:
            stop.set()
            if watcher is not None:
                watcher.join()

    @staticmethod
    def _expect(phase: str, step: dict[str, Any], result: Any, args: dict[str, Any]) -> None:
        if "expect" in step and not _holds(result, step["expect"], args):
            raise _PhaseFailed(f"{phase} refused{_reason(result, step)}")

    def _activate(
        self, device: DeviceAccess, step: dict[str, Any], args: dict[str, Any], progress: ProgressCallback | None
    ) -> bool:
        """Run the step after which the device restarts; whether its answer came. Sent once only:
        after the restart, a second request would be refused."""
        try:
            result = self._once(device, "activate", {"retry": False, **step}, args, progress)
        except ConnectionLost as err:
            if not err.sent:
                raise
            return False
        if result is None and "expect" in step:
            return False  # the connection closed before the body
        self._expect("activate", step, result, args)
        return True

    def _poll(
        self,
        device: DeviceAccess,
        phase: str,
        step: dict[str, Any],
        args: dict[str, Any],
        progress: ProgressCallback | None,
    ) -> None:
        timeout, interval = float(step.get("timeout", 30)), float(step.get("interval", 0.5))
        deadline = time.monotonic() + timeout
        while True:
            result = self._call(device, step, args)
            if "fail_if" in step and _holds(result, step["fail_if"], args):
                raise _PhaseFailed(f"{phase} failed{_reason(result, step)}")
            if _holds(result, step["until"], args):
                return
            fraction = _fraction(result, step.get("progress"))
            if fraction is not None:
                _report(progress, phase, fraction, f"{phase} {fraction:.0%}")
            if time.monotonic() >= deadline:
                raise _PhaseFailed(f"{phase} not done after {timeout:g} s{_reason(result, step)}")
            time.sleep(interval)

    def _watch(
        self,
        device: DeviceAccess,
        phase: str,
        spec: dict[str, Any],
        args: dict[str, Any],
        progress: ProgressCallback | None,
        stop: threading.Event,
    ) -> None:
        """Report what the device says it has done, until ``stop``."""
        best = 0.0
        while not stop.wait(float(spec.get("interval", 0.5))):
            try:
                result = self._call(device, dict(spec["poll"]), args)
            except EmbeddedRigError:
                continue  # busy or not answering: the step itself decides
            fraction = _fraction(result, spec)
            if fraction is not None and fraction > best and not stop.is_set():
                best = fraction
                done, total = _value(result, str(spec["done"])), _value(result, str(spec["total"]))
                _report(progress, phase, fraction, f"{phase} {int(done) // 1024}/{int(total) // 1024} KiB received")

    def _reconnect(
        self,
        device: DeviceAccess,
        step: dict[str, Any],
        args: dict[str, Any],
        uptime: float | None,
        unanswered: float | None,
    ) -> bool:
        """Wait until the device is back; ``False`` if ``down_first`` saw no restart, which only
        a lost answer to ``activate`` (sent at ``unanswered``) excuses."""
        timeout, interval = float(step.get("timeout", 60)), float(step.get("interval", 0.5))
        deadline = time.monotonic() + timeout
        if step.get("down_first"):
            while (result := self._answer(device, step, args)) is not _DOWN:
                now = _number(_value(result, str(step["uptime"]))) if uptime is not None else None
                if now is not None and now < uptime:
                    return True  # it restarted between two polls and answers again
                if unanswered is not None and time.monotonic() - unanswered >= RESTART_WAIT_S:
                    return False
                if time.monotonic() >= deadline:
                    raise _PhaseFailed(f"the device did not restart within {timeout:g} s")
                time.sleep(interval)
        while self._answer(device, step, args) is _DOWN:
            if time.monotonic() >= deadline:
                raise _PhaseFailed(f"the device did not come back within {timeout:g} s")
            time.sleep(interval)
        return True

    def _answer(self, device: DeviceAccess, step: dict[str, Any], args: dict[str, Any]) -> Any:
        try:
            return self._call(device, step, args)
        except EmbeddedRigError:
            return _DOWN

    def _uptime_before_restart(
        self, device: DeviceAccess, step: dict[str, Any], args: dict[str, Any]
    ) -> float | None:
        deadline = time.monotonic() + UPTIME_WAIT_S
        while True:
            result = self._answer(device, step, args)
            uptime = None if result is _DOWN else _number(_value(result, str(step["uptime"])))
            if uptime is None or uptime >= UPTIME_FLOOR or time.monotonic() >= deadline:
                return uptime
            time.sleep(float(step.get("interval", 0.5)))

    def _version(self, device: DeviceAccess, step: dict[str, Any], args: dict[str, Any]) -> str | None:
        result = self._call(device, step, args)
        value = select(result, str(step["version"])) if step.get("version") else result
        return None if value is None else str(value)

    def _check_image(self, image: ImageInfo, data: bytes) -> None:
        for check in self.config.get("image_check") or []:
            problem = _image_problem(check, data)
            if problem:
                hint = f" ({check['hint']})" if check.get("hint") else ""
                raise InvalidArgument(f"{image.path.name} is not an image for this target: {problem}{hint}")


def _image_problem(check: dict[str, Any], data: bytes) -> str | None:
    if not {"hex", "size", "multiple_of"} & set(check):
        raise ConfigError(f"step-updater: image_check needs hex, size or multiple_of, got {check!r}")
    if "hex" in check:
        offset, expected = int(check.get("offset", 0)), bytes.fromhex(str(check["hex"]))
        found = data[offset : offset + len(expected)]
        if found != expected:
            return f"expected {expected.hex()} at offset {offset}, found {found.hex() or 'nothing'}"
    if "size" in check and len(data) != int(check["size"]):
        return f"expected {int(check['size'])} bytes, it has {len(data)}"
    if "multiple_of" in check and len(data) % int(check["multiple_of"]):
        return f"expected a multiple of {int(check['multiple_of'])} bytes, it has {len(data)}"
    return None


def _holds(data: Any, condition: Any, args: dict[str, Any]) -> bool:
    if isinstance(condition, list):
        return any(_holds(data, c, args) for c in condition)
    if not isinstance(condition, dict):
        raise ConfigError(f"step-updater: a condition maps result paths to values, got {condition!r}")
    return all(_value(data, str(path)) == fill(value, args) for path, value in condition.items())


def _value(data: Any, path: str) -> Any:
    try:
        return select(data, path)
    except DeviceError:
        return _MISSING


def _number(value: Any) -> float | None:
    return float(value) if isinstance(value, int | float) and not isinstance(value, bool) else None


def _reason(result: Any, step: dict[str, Any]) -> str:
    if not step.get("reason"):
        return ""
    value = _value(result, str(step["reason"]))
    return "" if value is _MISSING else f": {value}"


def _fraction(result: Any, spec: Any) -> float | None:
    if not isinstance(spec, dict):
        return None
    done, total = _value(result, str(spec.get("done"))), _value(result, str(spec.get("total")))
    if isinstance(done, int | float) and isinstance(total, int | float) and total > 0:
        return min(1.0, max(0.0, done / total))
    return None


def _report(progress: ProgressCallback | None, phase: str, fraction: float, message: str) -> None:
    if progress is not None:
        progress(phase, fraction, message)
