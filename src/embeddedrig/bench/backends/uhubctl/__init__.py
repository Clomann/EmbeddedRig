"""uhubctl backend: an outlet that is one port of a managed USB hub, switched with
`uhubctl <https://github.com/mvp/uhubctl>`_.

Bench resource::

    dut-power: { type: power_switch, backend: uhubctl, location: "1-1", port: 3 }

``location`` and ``port`` are uhubctl's ``-l`` and ``-p``; ``uhubctl`` without arguments lists
the hubs it can switch, with their locations. Optional: ``exact: true`` (``-e``: only this
location; by default uhubctl switches the port on both halves of a USB3 hub, the USB2 and the
USB3 one, which most need for the power to go), ``repeat`` (``-r``: repeat the power off, for
devices that power themselves back on), ``args`` (more uhubctl options as a list, e.g. ``[-f]``
for a hub uhubctl doesn't know, ``[-N]`` for a device that doesn't answer), ``timeout`` (per
call, default 30 s), ``exe`` (the uhubctl to run, a name on ``PATH`` or a path; default
``uhubctl``: e.g. a wrapper that has the port switched on the host, where uhubctl can use sysfs).

``cycle`` is uhubctl's own (``-a cycle -d OFF_TIME``). The state comes from the port's status
lines: the port is on when a half of the hub reports it with ``power``. Bench status asks for that
status too (``check_present``), so it tells a hub or port that isn't there. On Linux uhubctl needs
write access to the hub's USB device (a udev rule, see uhubctl's README) or root. Without
sysfs (``-S``, or ``/sys`` read-only as in a container) the kernel may power a port with a device
behind it back on within seconds; uhubctl with sysfs, as root, keeps it off.
"""

from __future__ import annotations

import re
import subprocess
from typing import Any

from embeddedrig.bench.backends.base import Backend
from embeddedrig.bench.capabilities.power import PowerSwitch
from embeddedrig.core.errors import ConfigError, EmbeddedRigError, OperationTimeout, ToolFailed
from embeddedrig.core.host import HostContext

EXE = "uhubctl"
_HUB = re.compile(r"^(?:Current|New) status for hub (\S+) \[")
_PORT = re.compile(r"^\s+Port (\d+): [0-9a-f]{4}((?: [^\s\[]+)*)")


def _params(config: dict[str, Any]) -> dict[str, Any]:
    resource = {k: v for k, v in (config.get("resource") or {}).items() if k not in ("type", "backend")}
    return {**resource, **{k: v for k, v in config.items() if k not in ("resource", "board")}}


def port_state(output: str, port: int) -> bool | None:
    """Whether ``port`` is on, from uhubctl's output: on when any hub's last status block
    for it says ``power`` (a USB3 hub shows up as two hubs); ``None`` if no line names it."""
    last: dict[str, bool] = {}
    hub = None
    for line in output.splitlines():
        if m := _HUB.match(line):
            hub = m.group(1)
        elif (m := _PORT.match(line)) and hub is not None and int(m.group(1)) == port:
            last[hub] = "power" in m.group(2).split()
    return any(last.values()) if last else None


class UhubctlBackend(Backend, PowerSwitch):
    PROVIDES = frozenset({"power"})
    RESOURCE_TYPES = frozenset({"power_switch"})
    SETTINGS = frozenset({"location", "port", "exe", "exact", "repeat", "args", "timeout"})
    RESOURCE_SETTINGS = frozenset({"location", "port", "exe", "exact", "repeat", "args", "timeout"})

    def __init__(self, config: dict[str, Any], ctx: HostContext) -> None:
        super().__init__(config, ctx)
        params = _params(config)
        reason = _missing(params)
        if reason:
            raise ConfigError(f"uhubctl backend {reason}")
        self.location, self.port = str(params["location"]), int(params["port"])
        name = str(params.get("exe") or EXE)
        self.exe = ctx.which(name) or name
        self.options = ["-l", self.location, "-p", str(self.port)]
        if params.get("exact"):
            self.options.append("-e")
        if params.get("repeat"):
            self.options += ["-r", str(int(params["repeat"]))]
        self.options += [str(a) for a in params.get("args") or []]
        self.timeout = float(params.get("timeout", 30))

    @classmethod
    def check_available(cls, ctx: HostContext, config: dict[str, Any]) -> str | None:
        params = _params(config)
        exe = str(params.get("exe") or EXE)
        if ctx.which(exe) is None:
            if "/" in exe:
                return f"executable '{exe}' not found, or not executable"
            return f"executable '{exe}' not found on PATH (or set 'exe' to its path)"
        return _missing(params)

    @classmethod
    def check_present(cls, ctx: HostContext, config: dict[str, Any]) -> str | None:
        """Whether the hub and its port are there: uhubctl's status of the port, which switches
        nothing (through a wrapper such as a host service, also whether that answers)."""
        reason = cls.check_available(ctx, config)
        if reason:
            return reason
        try:
            cls(config, ctx).state()
        except EmbeddedRigError as exc:
            return str(exc)
        return None

    def set(self, on: bool) -> None:
        self._run("-a", "on" if on else "off")

    def cycle(self, off_time_s: float = 1.0) -> None:
        self._run("-a", "cycle", "-d", f"{off_time_s:g}", timeout=self.timeout + off_time_s)

    def state(self) -> bool | None:
        return port_state(self._run(), self.port)

    def _run(self, *action: str, timeout: float | None = None) -> str:
        argv = [self.exe, *self.options, *action]
        try:
            proc = subprocess.run(
                argv, check=False, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                timeout=timeout or self.timeout,
            )
        except subprocess.TimeoutExpired as exc:
            raise OperationTimeout(f"uhubctl timed out after {timeout or self.timeout:g} s", command=argv) from exc
        except OSError as exc:
            raise ToolFailed(f"cannot run {argv[0]}: {exc.strerror or exc}", command=argv) from exc
        tail = "\n".join(proc.stdout.strip().splitlines()[-15:])
        if proc.returncode != 0:
            first = next((line for line in proc.stdout.splitlines() if line.strip()), f"exit code {proc.returncode}")
            hint = "on Linux uhubctl needs a udev rule for the hub, or root" if "permission" in proc.stdout else (
                "run uhubctl without arguments to list the hubs and their locations")
            raise ToolFailed(f"uhubctl failed: {first}", command=argv, exit_code=proc.returncode, output=tail, hint=hint)
        if port_state(proc.stdout, self.port) is None:
            raise ToolFailed(
                f"uhubctl shows no port {self.port} on the hub at {self.location}", command=argv, output=tail,
                hint="run uhubctl -l LOCATION to see the hub's ports",
            )
        return proc.stdout


def _missing(params: dict[str, Any]) -> str | None:
    for key, option in (("location", "-l"), ("port", "-p")):
        if params.get(key) in (None, ""):
            return f"needs '{key}' (uhubctl's {option}; uhubctl without arguments lists the hubs)"
    return None
