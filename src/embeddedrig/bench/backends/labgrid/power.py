"""An outlet on the network, such as a smart plug or a switched power strip, through labgrid's
``NetworkPowerDriver``.

Bench resource::

    dut-power: { type: power_switch, backend: labgrid, model: shelly_gen2, host: "http://192.0.2.7", index: 0 }

``model`` is one of labgrid's power drivers (``shelly_gen1``, ``shelly_gen2``, ``tapo``, ``tplink``,
``rest``, ``netio``, ...); what ``host`` and ``index`` (default 0) mean is the model's, see its
docstring in ``labgrid/driver/power``. Some models need another Python package or their login in
environment variables (``tapo``: ``KASA_USERNAME``, ``KASA_PASSWORD``). ``timeout``: seconds per
call, default 30.

Most models wait for their device without a timeout, and labgrid's drivers must not overlap in
one process (see ``console``). So each call runs in a process of its own, which ``timeout`` ends:
this module as a program.
"""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from embeddedrig.bench.capabilities.power import PowerSwitch
from embeddedrig.core.errors import ConfigError, EmbeddedRigError, OperationTimeout, ToolFailed


class LabgridPowerSwitch(PowerSwitch):
    def __init__(self, config: dict[str, Any]) -> None:
        reason = self.problem(config)
        if reason:
            raise ConfigError(f"labgrid power switch {reason}")
        params = _params(config)
        self.port = {"model": params["model"], "host": str(params["host"]), "index": str(params.get("index", 0))}
        self.timeout = float(params.get("timeout", 30))

    @staticmethod
    def problem(config: dict[str, Any]) -> str | None:
        params = _params(config)
        for key in ("model", "host"):
            if not params.get(key):
                return f"needs '{key}'"
        if params["model"] not in models():
            return f"has no model '{params['model']}' (labgrid has: {', '.join(models())})"
        return None

    @classmethod
    def absent(cls, config: dict[str, Any]) -> str | None:
        """Whether the switch answers: asks for the outlet's state, switches nothing."""
        try:
            cls(config).state()
        except EmbeddedRigError as exc:
            return str(exc)
        return None

    def set(self, on: bool) -> None:
        self._call("on" if on else "off")

    def state(self) -> bool | None:
        return self._call("get")

    def close(self) -> None:
        pass  # nothing stays open between calls

    def _call(self, action: str) -> bool | None:
        login = urlsplit(self.port["host"]).netloc.rpartition("@")[0]  # keep it out of messages
        host = self.port["host"].replace(f"{login}@", "") if login else self.port["host"]
        what = f"power '{action}' on {self.port['model']} at {host}"
        try:
            proc = subprocess.run(
                [sys.executable, "-m", __name__], input=json.dumps({**self.port, "action": action}),
                check=False, capture_output=True, text=True, timeout=self.timeout,
            )
        except subprocess.TimeoutExpired as exc:
            raise OperationTimeout(f"{what} timed out after {self.timeout:g} s") from exc
        if proc.returncode != 0:
            stderr = proc.stderr.replace(f"{login}@", "") if login else proc.stderr
            lines = stderr.strip().splitlines() or [f"exit code {proc.returncode}"]
            raise ToolFailed(f"{what} failed: {lines[-1]}", output="\n".join(lines[-15:]))
        return json.loads(proc.stdout.splitlines()[-1])


def models() -> list[str]:
    """labgrid's power switch models, without importing labgrid (it takes a while)."""
    spec = importlib.util.find_spec("labgrid")
    folder = Path((spec.submodule_search_locations or [""])[0]) / "driver" / "power" if spec else None
    return sorted(p.stem for p in folder.glob("[a-z]*.py")) if folder else []


def _params(config: dict[str, Any]) -> dict[str, Any]:
    return {**(config.get("resource") or {}), **{k: v for k, v in config.items() if k not in ("resource", "board")}}


def _main() -> None:
    """Child process: one action on one outlet, from stdin; prints its state (``get``) as JSON."""
    port = json.load(sys.stdin)
    action = port.pop("action")
    from labgrid import Target
    from labgrid.driver import NetworkPowerDriver
    from labgrid.resource import NetworkPowerPort

    target = Target("power")
    NetworkPowerPort(target, None, **port)
    driver = NetworkPowerDriver(target, None)
    target.activate(driver)
    result = getattr(driver, action)()
    print(json.dumps(bool(result) if action == "get" and result is not None else None))


if __name__ == "__main__":
    _main()
