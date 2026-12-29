"""Saleae backend: Logic 8 and Logic Pro analyzers through the Logic 2 automation API (gRPC).

The API is served by the Logic 2 app (automation server enabled) or by the headless
``logic_automation_server`` that ships with ``logic2-automation`` (``pip install
embeddedrig[saleae]``); on a lab host that server can run in its own container and own the
analyzer, like a long-running OpenOCD owns the probe.

Resource parameters (bench profile):

- ``host``, ``port``: where the automation server listens (default ``127.0.0.1:10430``).
- ``device_id``: the analyzer to use; default: the only one connected. The server's
  simulation devices work too (``F4243`` is a simulated Logic 8).
- ``export_dir``: where the server writes exports, at the same path for this process (a
  volume both containers mount there). Default: a temporary directory, for a server on this
  machine.
- ``sample_rate_hz``: default digital sample rate (10 MS/s, which a Logic 8 offers with any
  number of channels).
- ``ui_port``: where, on ``host``, the viewer of a Logic 2 UI answers while that UI has the
  analyzer instead of the automation server (a bench that runs one or the other). With the
  automation port closed and this one open, the analyzer is reported as in use by the UI.
"""

from __future__ import annotations

import csv
import os
import shutil
import socket
import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from embeddedrig.bench.backends.base import Backend
from embeddedrig.bench.capabilities.logic import Capture, LogicAnalyzer, Trigger
from embeddedrig.core.errors import (
    ConfigError,
    EmbeddedRigError,
    InvalidArgument,
    OperationTimeout,
    ResourceUnavailable,
    TargetBusy,
    ToolFailed,
)
from embeddedrig.core.host import HostContext

DEFAULT_PORT = 10430
DEFAULT_SAMPLE_RATE_HZ = 10_000_000
_INSTALL_HINT = "pip install embeddedrig[saleae]"


def _address(config: dict[str, Any]) -> tuple[str, int]:
    res = config.get("resource") or {}
    return str(res.get("host") or "127.0.0.1"), int(res.get("port") or DEFAULT_PORT)


def _ui_open(config: dict[str, Any]) -> str | None:
    """Why the analyzer is taken, if the bench's Logic 2 UI answers on ``ui_port``."""
    res = config.get("resource") or {}
    if not res.get("ui_port"):
        return None
    host, port = _address(config)[0], int(res["ui_port"])
    try:
        with socket.create_connection((host, port), timeout=1.0):
            return f"the analyzer is in use by the Logic 2 UI (viewer at {host}:{port})"
    except OSError:
        return None


class SaleaeBackend(Backend, LogicAnalyzer):
    PROVIDES = frozenset({"logic"})
    RESOURCE_TYPES = frozenset({"logic_analyzer"})
    SETTINGS = frozenset()
    RESOURCE_SETTINGS = frozenset({"host", "port", "ui_port", "device_id", "sample_rate_hz", "export_dir"})

    def __init__(self, config: dict[str, Any], ctx: HostContext) -> None:
        super().__init__(config, ctx)
        self.res = config.get("resource") or {}
        self.host, self.port = _address(config)
        self._manager: Any = None

    @classmethod
    def check_available(cls, ctx: HostContext, config: dict[str, Any]) -> str | None:
        try:
            import saleae.automation  # noqa: F401
        except ImportError:
            return f"logic2-automation is not installed ({_INSTALL_HINT})"
        host, port = _address(config)
        try:
            with socket.create_connection((host, port), timeout=1.0):
                return None
        except OSError as exc:
            return _ui_open(config) or f"no Logic 2 automation server at {host}:{port}: {exc.strerror or exc}"

    @classmethod
    def check_present(cls, ctx: HostContext, config: dict[str, Any]) -> str | None:
        """Whether the analyzer itself is there: the automation server lists it (``device_id``,
        else any real one), not only answers: e.g. after its outlet is switched on (decision 0007)."""
        reason = cls.check_available(ctx, config)
        if reason:
            return reason
        from saleae import automation as a

        host, port = _address(config)
        wanted = (config.get("resource") or {}).get("device_id")
        try:
            manager = a.Manager.connect(address=host, port=port, connect_timeout_seconds=3.0)
        except Exception as exc:  # noqa: BLE001 - any failure means: not there yet
            return f"no Logic 2 automation server at {host}:{port}: {exc}"
        try:
            devices = manager.get_devices(include_simulation_devices=bool(wanted))
        except Exception as exc:  # noqa: BLE001
            return f"Logic 2 at {host}:{port} lists no devices: {exc}"
        finally:
            manager.close()
        ids = [d.device_id for d in devices if wanted or not d.is_simulation]
        if wanted:
            return None if str(wanted) in ids else f"analyzer {wanted} is not connected to Logic 2 at {host}:{port}"
        return None if ids else f"no analyzer connected to Logic 2 at {host}:{port}"

    # -- LogicAnalyzer -----------------------------------------------------------------
    def capture(
        self,
        channels: list[int],
        duration_s: float,
        sample_rate_hz: int | None = None,
        trigger: Trigger | None = None,
    ) -> Capture:
        from saleae import automation as a

        rate = int(sample_rate_hz or self.res.get("sample_rate_hz") or DEFAULT_SAMPLE_RATE_HZ)
        pre = float(trigger.get("pre_s", 0.0)) if trigger else 0.0
        if trigger:
            edge = trigger.get("edge", "rising")
            mode: Any = a.DigitalTriggerCaptureMode(
                trigger_type=a.DigitalTriggerType.RISING if edge == "rising" else a.DigitalTriggerType.FALLING,
                trigger_channel_index=trigger["channel"],
                after_trigger_seconds=duration_s,
                trim_data_seconds=pre or None,  # 0 would keep everything before the trigger
            )
            wait_s = float(trigger.get("timeout_s", 10.0)) + duration_s
        else:
            mode = a.TimedCaptureMode(duration_seconds=duration_s)
            wait_s = duration_s + 30.0
        device = a.LogicDeviceConfiguration(enabled_digital_channels=list(channels), digital_sample_rate=rate)

        with self._errors():
            manager = self._connect()
            device_id = self._device_id(manager)
            capture = manager.start_capture(
                device_id=device_id,
                device_configuration=device,
                capture_configuration=a.CaptureConfiguration(capture_mode=mode),
            )
            export = Path(self.res.get("export_dir") or Path(tempfile.gettempdir()) / "embeddedrig-saleae")
            export = export / f"capture-{os.getpid()}-{time.time_ns()}"
            try:
                try:
                    capture.wait(timeout_seconds=wait_s)
                except a.errors.WaitTimeoutError:
                    capture.stop()
                    what = f"{edge} edge on channel {trigger['channel']}" if trigger else "the end of the capture"
                    raise OperationTimeout(f"saleae: no {what} within {wait_s:g} s", device=device_id) from None
                export.mkdir(parents=True)
                export.chmod(0o777)  # the server may run as another user
                capture.export_raw_data_csv(str(export), digital_channels=list(channels))
                fd, local = tempfile.mkstemp(prefix="saleae-", suffix=".csv")
                os.close(fd)
                start = _copy_from(export / "digital.csv", Path(local), 0.0 - pre)
            finally:
                capture.close()
                shutil.rmtree(export, ignore_errors=True)
        return Capture(Path(local), tuple(channels), rate, duration_s - start, start)

    def close(self) -> None:
        if self._manager is not None:
            try:
                self._manager.close()
            finally:
                self._manager = None

    # -- helpers -----------------------------------------------------------------------
    def _connect(self) -> Any:
        if self._manager is None:
            from saleae import automation as a

            self._manager = a.Manager.connect(address=self.host, port=self.port, connect_timeout_seconds=3.0)
        return self._manager

    def _device_id(self, manager: Any) -> str:
        wanted = self.res.get("device_id")
        if wanted:
            return str(wanted)
        devices = [d.device_id for d in manager.get_devices() if not d.is_simulation]
        if not devices:
            raise ResourceUnavailable(
                f"saleae: no analyzer connected to the automation server at {self.host}:{self.port}",
                hint="plug it in; on Linux the host's udev rules must give access to it",
            )
        if len(devices) > 1:
            raise ConfigError("saleae: several analyzers connected; set device_id in the bench resource",
                              available=devices)
        return devices[0]

    @contextmanager
    def _errors(self) -> Iterator[None]:
        """Saleae and gRPC errors as EmbeddedRig errors; a broken connection is reopened next time."""
        import grpc
        from saleae.automation import errors as e

        where = f"{self.host}:{self.port}"
        try:
            yield
        except EmbeddedRigError:
            raise
        except grpc.RpcError as exc:
            self.close()
            busy = _ui_open(self.config)
            if busy:
                raise TargetBusy(f"saleae: {busy}", hint="retry once the UI has closed") from None
            detail = exc.details() if hasattr(exc, "details") else str(exc)
            raise ResourceUnavailable(f"saleae: automation server at {where}: {detail}",
                                      hint="start the Logic 2 automation server") from None
        except e.MissingDeviceError as exc:  # also DeviceUnavailableError
            raise ResourceUnavailable(f"saleae: {exc}") from None
        except e.InvalidRequestError as exc:
            raise InvalidArgument(f"saleae: {exc}") from None
        except e.ExportError as exc:
            raise ToolFailed(
                f"saleae: {exc}",
                hint="export_dir must be a directory the automation server and EmbeddedRig see at the same path",
            ) from None
        except e.SaleaeError as exc:
            raise ToolFailed(f"saleae: {type(exc).__name__}: {exc}") from None


def _copy_from(src: Path, dst: Path, start: float) -> float:
    """Copy the exported CSV, dropping rows before ``start`` but keeping the level there.

    Returns where the data starts: later than ``start`` if the trigger came before that much
    had been recorded."""
    first: float | None = None
    with src.open(newline="") as f, dst.open("w", newline="") as out:
        reader, writer = csv.reader(f), csv.writer(out)
        writer.writerow(next(reader))
        before: list[str] | None = None
        for row in reader:
            if not row:
                continue
            t = float(row[0])
            if t < start:
                before = row
                continue
            if before is not None and t > start:
                writer.writerow([f"{start:.9f}", *before[1:]])
                first = start if first is None else first
            before = None
            writer.writerow(row)
            first = t if first is None else first
        if before is not None:
            writer.writerow([f"{start:.9f}", *before[1:]])
            first = start if first is None else first
    return start if first is None else first
