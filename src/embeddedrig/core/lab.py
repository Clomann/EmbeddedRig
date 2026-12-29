"""The core's facade for front ends: everything an MCP tool, fixture or CLI command does.

Front ends call ``Lab`` methods and pass the returned ``Result`` through unchanged.
"""

from __future__ import annotations

import inspect
import json
import os
import sys
import threading
import time
import zlib
from collections import Counter
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from typing import Any

from embeddedrig.bench.capabilities import CAPABILITY_INTERFACES
from embeddedrig.bench.capabilities.can import FrameFilter, parse_frame
from embeddedrig.bench.capabilities.console import StreamConsole
from embeddedrig.bench.capabilities.debug import GdbServer
from embeddedrig.bench.capabilities.logic import Capture, Trigger
from embeddedrig.core import debug, renamed
from embeddedrig.core.config.loader import load_profiles
from embeddedrig.core.config.models import CapabilitySpec, GdbSpec, InterfaceSpec
from embeddedrig.core.cortex_m_fault import decode as decode_fault
from embeddedrig.core.decoders import Line
from embeddedrig.core.decoders import build as build_decoders
from embeddedrig.core.decoders import signals_of as decoded_signals
from embeddedrig.core.elf import memory_map, open_elf, parse_address, where
from embeddedrig.core.errors import (
    BuildFailed,
    ConfigError,
    DeviceError,
    EmbeddedRigError,
    InvalidArgument,
    NoDriverAvailable,
    NotSupported,
    OperationTimeout,
    ResourceUnavailable,
    SafetyRefused,
    TargetBusy,
    ToolFailed,
    UpdateFailed,
)
from embeddedrig.core.factory import Factory, Registry, Selection
from embeddedrig.core.holds import run_attached
from embeddedrig.core.host import HostContext
from embeddedrig.core.interfaces import DeviceInterface
from embeddedrig.core.journal import Journal
from embeddedrig.core.journal_export import to_pytest
from embeddedrig.core.leases import LeaseManager, default_state_dir
from embeddedrig.core.progress import HEARTBEAT_S, Progress, heartbeat
from embeddedrig.core.progress import report as report_progress
from embeddedrig.core.resources import (
    config_mistake,
    off_outlet,
    open_switch,
    probe_resource,
    wait_until_present,
)
from embeddedrig.core.results import Artifact, Result
from embeddedrig.core.runtime import OnDemand, TargetRuntime, tool_hosts, used_resources
from embeddedrig.core.schema import check_result, coerce, validate_args
from embeddedrig.core.shared_port import ConsoleTransport
from embeddedrig.core.signals import (
    QUANTITIES,
    Recording,
    describe,
    describe_measure,
    gpio_line,
    logic_channels,
    measure,
    read_capture,
    summarize,
    write_capture,
)
from embeddedrig.core.states import parse_step
from embeddedrig.core.target import Target, TargetRegistry
from embeddedrig.core.test_runs import run_suite
from embeddedrig.device.api.bindings import resolve_binding
from embeddedrig.device.api.operations import Operation, OperationKind
from embeddedrig.device.transports.base import TransferProgress
from embeddedrig.device.updaters.base import PHASES as UPDATE_PHASES
from embeddedrig.device.updaters.base import DeviceAccess, Updater
from embeddedrig.device.updaters.base import ImageInfo as UpdateImage

# capability kind -> registry group (everything else is a bench backend)
_CAPABILITY_GROUPS = {"update": "updaters"}
# artifact names tried, in order, when flash gets no image
_IMAGE_ARTIFACTS = ("image", "image_bin", "hex", "elf")
_LOG_TAIL_LINES = 30
_MAX_CAPTURE_S = 60.0
_POWER_ACTIONS = ("on", "off", "cycle")
_MAX_OFF_S = 600.0
_MAX_POWER_MEASURE_S = 600.0
_GPIO_LEVELS = ("high", "low", "release")
_MAX_PULSE_S = 60.0
_MAX_CAN_S = 600.0
_HEALTH_INTERVAL_S = 0.2
_PORT_BACK_S = 10.0  # for a serial port that a flash or reset takes away


def _guarded(fn: Callable[..., Result]) -> Callable[..., Result]:
    def wrapper(*args: Any, **kwargs: Any) -> Result:
        try:
            return fn(*args, **kwargs)
        except EmbeddedRigError as err:
            return Result.failure(err)

    wrapper.__name__ = fn.__name__
    wrapper.__doc__ = fn.__doc__
    return wrapper


def _target_op(fn: Callable[..., Result]) -> Callable[..., Result]:
    """A guarded operation on target ``name``: it keeps the target's lease from going idle and
    goes into the journal, unless another operation (e.g. ``ensure_state``) called it."""
    signature = inspect.signature(fn)

    def wrapper(self: Lab, name: str, *args: Any, **kwargs: Any) -> Result:
        depth = getattr(self._local, "depth", 0)
        started = time.monotonic()
        self._local.depth = depth + 1
        if depth == 0:
            self._local.notes = []  # what an operation did on its own, e.g. switch an analyzer on
        kwargs, old_names = renamed.arguments(fn.__name__, kwargs)
        try:
            with self._activity(name):
                try:
                    result = fn(self, name, *args, **kwargs)
                except EmbeddedRigError as err:
                    result = Result.failure(err)
        finally:
            self._local.depth = depth
        if depth == 0 and (self._local.notes or old_names):
            result.warnings = old_names + self._local.notes + result.warnings
        if depth == 0:
            bound = signature.bind(self, name, *args, **kwargs)
            bound.apply_defaults()
            call = {k: v for k, v in bound.arguments.items() if k not in ("self", "name", "progress")}
            self._record(fn.__name__, name, call, result, time.monotonic() - started)
        return result

    wrapper.__name__ = fn.__name__
    wrapper.__doc__ = fn.__doc__
    wrapper.__wrapped__ = fn  # type: ignore[attr-defined]  # inspect.signature sees the parameters
    wrapper.journaled = True  # type: ignore[attr-defined]
    return wrapper


class Lab:
    def __init__(
        self,
        profiles: Path | Sequence[Path],
        *,
        registry: Registry | None = None,
        ctx: HostContext | None = None,
        env: Mapping[str, str] | None = None,
        state_dir: Path | None = None,
        holder: str | None = None,
        lease_idle_s: float | None = None,
    ) -> None:
        """``profiles``: the profiles folder, or several, where the first with a name wins.
        ``lease_idle_s``: release a target's lease and sessions after this long without an
        operation on it (``None``: keep them until ``release`` or ``close``)."""
        self.profile_folders = [Path(profiles)] if isinstance(profiles, (str, Path)) else list(profiles)
        self.registry = registry or Registry.from_entry_points()
        self.ctx = ctx or HostContext.current()
        self.factory = Factory(self.registry, self.ctx)
        self._env = env
        self.state_dir = Path(state_dir or default_state_dir())
        self.leases = LeaseManager(self.state_dir / "leases")
        self.holder = holder or f"{Path(sys.argv[0]).name or 'embeddedrig'}:{os.getpid()}"
        self._runtimes: dict[str, TargetRuntime] = {}
        self.progress_interval = HEARTBEAT_S
        self.lease_idle_s = lease_idle_s
        self._lock = threading.RLock()
        self._busy: dict[str, int] = {}
        self._last_used: dict[str, float] = {}
        self._reaper: threading.Thread | None = None
        self._closed = threading.Event()
        self._local = threading.local()  # call depth of operations, per thread
        self._testing: dict[str, str] = {}  # target -> suite that test_run runs on it
        self.journal = Journal(self.state_dir / "journal.jsonl", self.holder)
        self.reload()

    def reload(self) -> None:
        self.profiles = load_profiles(self.profile_folders, self.registry, self._env)
        self.targets = TargetRegistry(self.profiles)

    def _profiles_path(self) -> str:
        return os.pathsep.join(str(folder) for folder in self.profile_folders)

    def _profile_warnings(self) -> list[str]:
        return [f"profile error: {e}" for e in self.profiles.errors] + self.profiles.warnings + [
            f"plugin error: {e}" for e in self.registry.load_errors
        ]

    # -- discovery ---------------------------------------------------------------------
    @_guarded
    def list_targets(self) -> Result:
        """All targets with board, bench, API and the number of configuration problems."""
        targets = [self.targets.get(n).summary() for n in self.targets.names()]
        return Result.success(
            f"{len(targets)} target(s): {', '.join(t['name'] for t in targets) or 'none'}",
            {"targets": targets, "profiles": self._profiles_path()},
            warnings=self._profile_warnings(),
        )

    @_guarded
    def describe_target(self, name: str) -> Result:
        """Capabilities with selected drivers, interfaces, operations, states, signals."""
        t = self.targets.get(name)
        # The lease first: the checks below can take a while, longer than an idle release.
        lease = self._lease_info(t.name)
        debugging = self._debug_info(t)
        caps = {kind: self._describe_capability(t, kind) for kind in t.profile.capabilities}
        ifaces = {n: self._describe_interface(t, n) for n in t.profile.interfaces}
        ops = []
        if t.api:
            for op in t.api.operations.values():
                d = op.describe()
                d["interfaces"] = [i for i in d["interfaces"] if i in t.profile.interfaces]
                ops.append(d)

        warnings = [f"config: {p}" for p in t.problems]
        warnings += [f"capability '{k}': {c['problem']}" for k, c in caps.items() if c.get("problem")]
        warnings += [f"interface '{k}': {i['problem']}" for k, i in ifaces.items() if i.get("problem")]
        gdb: dict[str, Any] | None = None
        if isinstance(t.profile.gdb, GdbSpec):
            gdb = self._describe_gdb(t, t.profile.gdb)
            if gdb.get("problem"):
                warnings.append(f"gdb: {gdb['problem']}")
        elif t.profile.gdb:
            gdb = {core: self._describe_gdb(t, spec) for core, spec in t.profile.gdb.items()}
            warnings += [f"gdb '{core}': {d['problem']}" for core, d in gdb.items() if d.get("problem")]

        n_caps = sum(1 for c in caps.values() if c["selected"] or c.get("off"))
        n_ifaces = sum(1 for i in ifaces.values() if i["usable"])
        data = {
            "name": t.name,
            "description": t.profile.description,
            "board": t.board.model_dump() if t.board else t.profile.board,
            "bench": t.profile.bench,
            "capabilities": caps,
            "interfaces": ifaces,
            "default_interface": t.profile.default_interface,
            "operations": ops,
            "states": {k: v for k, v in t.profile.states.items()},
            "signals": t.profile.wiring,
            "gdb": gdb,
            "debug": debugging,
            "lease": lease,
        }
        summary = (
            f"{t.name}: {n_caps}/{len(caps)} capabilities and {n_ifaces}/{len(ifaces)} interfaces "
            f"usable, {len(ops)} operation(s)"
        )
        return Result.success(summary, data, warnings=warnings)

    @_guarded
    def bench_status(self, bench: str | None = None) -> Result:
        """Probe the resources of one bench (or all benches). ``bench`` may also name a target:
        then those it uses."""
        benches = self.profiles.benches
        target = None
        if bench and bench not in benches and bench in self.profiles.targets:
            target = self.targets.get(bench)
            bench = target.profile.bench
        elif bench and bench not in benches:
            raise ConfigError(
                f"unknown bench '{bench}' (benches: {', '.join(sorted(benches)) or 'none'})",
                available=sorted(benches), targets=self.targets.names(),
            )
        names = [bench] if bench else sorted(benches)
        used = [*used_resources(target), *tool_hosts(target)] if target else None
        out: dict[str, Any] = {}
        counts: dict[str, int] = {}
        for b in names:
            profile = benches.get(b)
            if profile is None:  # a target's
                raise ConfigError(f"bench '{b}' not found", available=sorted(benches))
            statuses = [
                probe_resource(n, r, self.registry, self.ctx, outlets=profile.resources)
                for n, r in profile.resources.items() if used is None or n in used
            ]
            out[b] = {s.name: s.to_dict() for s in statuses}
            for s in statuses:
                counts[s.status] = counts.get(s.status, 0) + 1
        summary = ", ".join(f"{v} {k}" for k, v in sorted(counts.items())) or "no resources"
        checked = f"{target.name} on {bench}" if target else ", ".join(names)
        return Result.success(f"{checked}: {summary}", {"benches": out})

    @_guarded
    def registry_info(self) -> Result:
        """Installed implementations per group."""
        data = self.registry.describe()
        total = sum(len(v) for k, v in data.items() if k != "load_errors")
        return Result.success(f"{total} implementation(s) installed", data, warnings=self._profile_warnings())

    # -- observation: no lease, no cursor moves, not journaled --------------------------
    @_guarded
    def profiles_info(self) -> Result:
        """The loaded profiles as the core sees them (validated, defaults filled in, ``${VAR}``
        expanded), each with its source file, plus the problems found while loading."""
        ps = self.profiles

        def section(folder: str, items: Mapping[str, Any]) -> dict[str, Any]:
            return {
                n: {"source": ps.sources.get(f"{folder}/{n}"), "profile": m.model_dump(mode="json")}
                for n, m in sorted(items.items())
            }

        data = {
            "roots": [str(root) for root in ps.roots],
            "benches": section("benches", ps.benches),
            "boards": section("boards", ps.boards),
            "targets": section("targets", ps.targets),
            "apis": section("apis", ps.apis),
            "errors": list(ps.errors),
            "warnings": list(ps.warnings),
            "target_problems": dict(ps.target_problems),
        }
        counts = ", ".join(f"{len(data[k])} {k}" for k in ("benches", "boards", "targets", "apis"))
        problems = len(ps.errors) + sum(len(v) for v in ps.target_problems.values())
        return Result.success(f"{counts} from {self._profiles_path()} ({problems} problem(s))", data)

    @_guarded
    def lease_status(self) -> Result:
        """Who holds each target and bench resource: this process or any other one that shares
        the state directory (``None``: free)."""
        targets = {n: self._lease_info(n) for n in self.targets.names()}
        resources: dict[str, Any] = {}
        for bench, profile in sorted(self.profiles.benches.items()):
            for res in profile.resources:
                info = self.leases.holder(f"resource:{bench}/{res}")
                if info is not None:
                    here = info.get("holder") == self.holder and info.get("pid") == os.getpid()
                    info = {**info, "held_here": here}
                resources[f"{bench}/{res}"] = info
        n_t = sum(1 for v in targets.values() if v)
        n_r = sum(1 for v in resources.values() if v)
        summary = f"{n_t}/{len(targets)} target(s) and {n_r}/{len(resources)} resource(s) leased"
        return Result.success(summary, {"targets": targets, "resources": resources})

    @_guarded
    def journal_read(self, since: int | None = None, limit: int = 100, target: str | None = None) -> Result:
        """Operations on the bench by every process sharing the state directory, oldest first:
        at most ``limit`` entries after cursor ``since`` (default: the last ``limit``). ``target``
        filters the page, so it may hold fewer entries."""
        page = self.journal.read(since, limit)
        if target is not None:
            page["entries"] = [e for e in page["entries"] if e.get("target") == target]
        n = len(page["entries"])
        return Result.success(
            f"{n} journal entr{'y' if n == 1 else 'ies'}", {**page, "file": str(self.journal.path)}
        )

    @_guarded
    def journal_export(self, target: str, since: int | None = None, holder: str | None = None) -> Result:
        """A pytest file that replays the journaled operations on ``target`` (after cursor
        ``since``, only those of ``holder`` if given) through the pytest plugin. Steps must
        succeed, or fail with the recorded code, again; see ``core.journal_export``."""
        entries, cursor, reset = [], since or 0, False
        while True:
            page = self.journal.read(cursor, 1000)
            reset = reset or page["reset"]
            entries += [
                e for e in page["entries"]
                if e.get("target") == target and (holder is None or e.get("holder") == holder)
            ]
            if not page["entries"] or page["end"] == cursor:
                break
            cursor = page["end"]
        code, steps, skipped = to_pytest(entries, target, _journaled_signature)
        data = {"code": code, "steps": steps, "skipped": skipped, "end": cursor, "reset": reset}
        warnings = [f"{len(skipped)} journal entr{'y' if len(skipped) == 1 else 'ies'} left out"] if skipped else []
        return Result.success(f"{target}: {steps} step(s) exported as a pytest file", data, warnings=warnings)

    @_guarded
    def console_peek(self, name: str, since: int | None = None, max_chars: int = 4000) -> Result:
        """Console output this process has buffered for the target after cursor ``since``
        (default: all of it), without taking the lease or moving anyone's read cursor. Output is
        only there once an operation opened the console (``open`` says whether it is)."""
        self.targets.get(name)
        with self._lock:
            rt = self._runtimes.get(name)
        console = rt.opened.get("console") if rt is not None else None
        if console is None:
            return Result.success(
                f"{name}: console not open in this process", {"open": False, "text": "", "end": since or 0}
            )
        chunk = console.read(since)
        text = chunk.text[-max_chars:] if max_chars > 0 else chunk.text
        data = {
            "open": True,
            "text": text,
            "start": chunk.start,
            "end": chunk.end,
            "truncated": len(chunk.text) - len(text),
            "dropped": chunk.dropped,
        }
        return Result.success(f"{name}: {len(chunk.text)} character(s) of console output", data)

    # -- build, flash, reset ----------------------------------------------------------
    @_target_op
    def build(self, name: str, variant: str | None = None, *, progress: Progress | None = None) -> Result:
        """Run the target's build; the artifacts become the default image for ``flash``."""
        rt = self._runtime(name)
        rt.state = None
        builder = self._capability(rt, "build")
        with heartbeat(progress, f"{name}: building", interval=self.progress_interval):
            report = builder.build(variant)
        log = self._write_log(name, "build", report.log)
        tail = "\n".join(report.log.rstrip().splitlines()[-_LOG_TAIL_LINES:])
        if not report.ok:
            raise BuildFailed(f"{name}: build failed", log_tail=tail, log=str(log), variant=variant)
        rt.artifacts = dict(report.artifacts)
        missing = sorted(set(builder.artifacts()) - set(report.artifacts))
        artifacts = [_file_artifact(k, p) for k, p in report.artifacts.items()] + [_file_artifact("build.log", log)]
        data = {
            "variant": variant,
            "duration_s": round(report.duration_s, 3),
            "artifacts": {k: str(p) for k, p in report.artifacts.items()},
            "log_tail": tail,
        }
        warnings = [f"declared artifact '{k}' was not produced" for k in missing]
        summary = f"{name}: build ok in {report.duration_s:.1f} s ({', '.join(report.artifacts) or 'no artifacts'})"
        return Result.success(summary, data, artifacts=artifacts, warnings=warnings)

    @_target_op
    def flash(
        self,
        name: str,
        image: str | None = None,
        erase: bool = False,
        verify: bool = True,
        confirm: bool = False,
        wait_s: float | None = None,
        slot: str | None = None,
        *,
        progress: Progress | None = None,
    ) -> Result:
        """Program an image: an artifact name, a path, or (default) the last build's image, verify
        it, then let the target run it (``running``; a failed flash also lets it run, if it can).
        ``erase`` wipes the whole flash first: the profile must allow it, and ``confirm`` must
        be true. ``wait_s``: then wait until the device answers, as for ``reset``. ``slot``: which
        of the profile's ``slots`` (e.g. one per core) gets it; default: the one whose image has
        the same file name. Without ``image`` the slot's own is flashed."""
        rt = self._runtime(name)
        iface = self._health_interface(rt, wait_s)
        debug.check_free(rt, "flash")
        if erase:
            _check_dangerous(rt.target, "flash.erase_all", "erasing the whole flash", confirm)
        path, slot, base = self._flash_image(rt, image, slot)
        rt.state = None
        with (
            self._flash_tool(rt, "flash") as (flasher, warnings),
            heartbeat(progress, f"{name}: flashing {path.name}", interval=self.progress_interval),
        ):
            report = flasher.flash(path, erase=erase, verify=verify, base_address=base)
        runs_since = time.monotonic()
        data: dict[str, Any] = {
            "image": str(report.image),
            "bytes": report.bytes_written,
            "verified": report.verified,
            "duration_s": round(report.duration_s, 3),
            "running": report.running,
            "slot": slot,
        }
        if report.running is False:
            warnings.append(f"the target may still be halted: {report.detail}")
        check = "verified" if report.verified else "not verified"
        runs = ", the target runs it" if report.running else ""
        where_to = f" to {slot}" if slot else ""
        summary = f"{name}: flashed {path.name}{where_to} ({report.bytes_written} bytes, {check}){runs}"
        if iface is not None:
            data["up"] = self._wait_until_up(rt, iface, wait_s, runs_since, summary, progress)
            summary += f"; {iface} answers after {data['up']['after_s']:.1f} s"
        return Result.success(summary, data, warnings=warnings)

    @_target_op
    def reset(
        self, name: str, kind: str = "hard", wait_s: float | None = None, *, progress: Progress | None = None
    ) -> Result:
        """Reset the target: ``hard``, ``soft`` or ``halt`` (stay halted after reset). ``wait_s``:
        then wait, at most this many seconds, until the device answers the ``health`` request of
        an interface (the default one, else the first that has one); ``up`` says after how long.
        Fails with ``timeout`` if it doesn't."""
        if kind not in ("hard", "soft", "halt"):
            raise InvalidArgument(f"unknown reset kind '{kind}'", available=["hard", "soft", "halt"])
        if kind == "halt" and wait_s is not None:
            raise InvalidArgument("a halted target answers nothing: leave out wait_s, or reset it hard or soft")
        rt = self._runtime(name)
        iface = self._health_interface(rt, wait_s)
        debug.check_free(rt, "reset")
        rt.state = None
        with self._flash_tool(rt, "reset") as (resetter, warnings):
            resetter.reset(kind)
        done = time.monotonic()
        summary, data = f"{name}: {kind} reset", {"kind": kind, "console_cursor": rt.console_mark}
        if iface is not None:
            data["up"] = self._wait_until_up(rt, iface, wait_s, done, summary, progress)
            summary += f"; {iface} answers after {data['up']['after_s']:.1f} s"
        return Result.success(summary, data, warnings=warnings)

    @_target_op
    def power(
        self,
        name: str,
        action: str,
        off_time_s: float = 1.0,
        wait_s: float | None = None,
        *,
        progress: Progress | None = None,
    ) -> Result:
        """Switch the target's power through its outlet (the ``power`` capability): ``on``,
        ``off``, or ``cycle`` (off, ``off_time_s`` seconds, on). Sessions on the bench resources
        that lose power with the target (``powers``, e.g. a probe and a USB-UART on the same
        cable) are closed before the power goes; once it is back, this waits until they are
        present again (``powers_timeout``) and reports when each was. One that never can be, as it
        is configured, refuses ``on`` and ``cycle`` before anything is switched. Reports the outlet's
        state when its switch can tell. ``wait_s``: after power on, wait until the device answers,
        as for ``reset``. Not gated: cutting the power is a normal step on a bench."""
        if action not in _POWER_ACTIONS:
            raise InvalidArgument(f"unknown power action '{action}'", available=list(_POWER_ACTIONS))
        if not 0 <= off_time_s <= _MAX_OFF_S:
            raise InvalidArgument(f"off_time_s must be between 0 and {_MAX_OFF_S:g} s")
        if action == "off" and wait_s is not None:
            raise InvalidArgument("a target without power answers nothing: leave out wait_s")
        rt = self._runtime(name)
        iface = self._health_interface(rt, wait_s)
        debug.check_free(rt, "power")
        t = rt.target
        switch = self._capability(rt, "power")
        spec = t.profile.capabilities["power"]
        powered = {n: r for n, r in (t.resource(ref) for ref in spec.powers) if r is not None}
        mistakes = "; ".join(f"{n}: {m}" for n, r in powered.items() if (m := config_mistake(r)))
        if mistakes and action != "off":
            raise ConfigError(
                f"{name}: not switched, as this could never come back after power on: {mistakes}",
                hint="correct the bench resource, or take it out of the power capability's powers",
            )
        console = t.profile.capabilities.get("console")
        console_powered = console is not None and console.resource and t.resource(console.resource)[0] in powered
        rt.state = None
        was_off = action == "cycle" or (spec.resource and t.resource(spec.resource)[0] in rt.held_off)
        if spec.resource:  # an outlet that resources powered on demand need: off means off
            (rt.held_off.add if action == "off" else rt.held_off.discard)(t.resource(spec.resource)[0])
        warnings: list[str] = [f"power on will be refused: {mistakes}"] if mistakes else []
        if action != "on":
            warnings += [f"close: {e}" for e in rt.close_sessions_on(powered)]
        if action != "off" and not console_powered:
            warnings += self._mark_outputs(rt)  # catches the boot output
        started = time.monotonic()
        back: dict[str, Any] = {}
        with heartbeat(progress, f"{name}: power {action}", interval=self.progress_interval):
            if action == "cycle":
                switch.cycle(off_time_s)
            else:
                switch.set(action == "on")
            switched = time.monotonic()
            if action != "off" and powered:
                back = wait_until_present(powered, self.registry, self.ctx, spec.powers_timeout)
        took = time.monotonic() - started
        missing = sorted(n for n, s in back.items() if s["after_s"] is None)
        if missing:
            raise ResourceUnavailable(
                f"{name}: power is on, but {', '.join(missing)} did not come back within {spec.powers_timeout:g} s",
                resources=back,
                hint="check the cable and the device; bench_status shows what is missing",
            )
        if action != "off" and console_powered:
            warnings += self._mark_outputs(rt)  # open again now that its port is back
            if was_off:  # it may have read what the target wrote before (RTT): that is boot output too
                rt.console_mark = 0
        state = switch.state()
        if state is not None and state != (action != "off"):
            warnings.append(f"the switch reports the outlet {'on' if state else 'off'} after '{action}'")
        shown = "unknown" if state is None else ("on" if state else "off")
        data = {
            "action": action,
            "state": None if state is None else shown,
            "off_time_s": off_time_s if action == "cycle" else None,
            "duration_s": round(took, 3),
            "powers": sorted(powered),
            "back": back,
            "console_cursor": rt.console_mark,
        }
        summary = f"{name}: power {action} (outlet {shown})"
        if back:
            summary += "; back: " + ", ".join(f"{n} after {s['after_s']:.1f} s" for n, s in back.items())
        if iface is not None:
            data["up"] = self._wait_until_up(rt, iface, wait_s, switched, summary, progress)
            summary += f"; {iface} answers after {data['up']['after_s']:.1f} s"
        return Result.success(summary, data, warnings=warnings)

    @_target_op
    def power_measure(self, name: str, duration_s: float = 0.0, *, progress: Progress | None = None) -> Result:
        """Voltage and current at the target's outlet, if its switch can measure (a bench supply): once, or
        as often as it answers for ``duration_s`` seconds, then as mean, min and max. Switches nothing."""
        if not 0 <= duration_s <= _MAX_POWER_MEASURE_S:
            raise InvalidArgument(f"duration_s must be between 0 and {_MAX_POWER_MEASURE_S:g} s")
        switch = self._capability(self._runtime(name), "power")
        readings: list[tuple[float, float]] = []
        end = time.monotonic() + duration_s
        with heartbeat(progress, f"{name}: measuring voltage and current", interval=self.progress_interval):
            while not readings or time.monotonic() < end:
                reading = switch.measure()
                if reading is None:
                    raise NotSupported(f"{name}: its power switch can't measure")
                readings.append(reading)
        columns = {"volts": [r[0] for r in readings], "amps": [r[1] for r in readings], "watts": [r[0] * r[1] for r in readings]}
        data: dict[str, Any] = {k: {"mean": sum(v) / len(v), "min": min(v), "max": max(v)} for k, v in columns.items()}
        volts, amps = data["volts"]["mean"], data["amps"]
        spread = f" (min {amps['min']:.4g}, max {amps['max']:.4g}, {len(readings)} readings)" if len(readings) > 1 else ""
        return Result.success(f"{name}: {volts:.4g} V, {amps['mean']:.4g} A{spread}", {**data, "readings": len(readings)})

    # -- signals -----------------------------------------------------------------------
    @_target_op
    def signal_capture(
        self,
        name: str,
        signals: list[str],
        duration_s: float = 0.1,
        sample_rate_hz: int | None = None,
        trigger: str | None = None,
        edge: str = "rising",
        pre_trigger_s: float = 0.0,
        timeout_s: float = 10.0,
        *,
        progress: Progress | None = None,
    ) -> Result:
        """Record wired signals with the target's logic analyzer and measure each of them.

        With ``trigger`` (a signal), recording starts at its ``edge`` and keeps
        ``pre_trigger_s`` before it; waiting longer than ``timeout_s`` fails.
        """
        rec, channels, capture = self._record_signals(
            name, signals, duration_s, sample_rate_hz, trigger, edge, pre_trigger_s, timeout_s, progress
        )
        stats = {s: {"channel": channels[i], **summarize(rec.rows, i, rec.start, rec.end)}
                 for i, s in enumerate(rec.names)}
        data = {
            "signals": stats,
            "sample_rate_hz": capture.sample_rate_hz,
            "start_s": capture.start_s,
            "duration_s": capture.duration_s,
            "trigger": {"signal": trigger, "edge": edge} if trigger else None,
            "file": str(rec.path),
        }
        summary = f"{name}: " + "; ".join(describe(s, stats[s]) for s in rec.names)
        return Result.success(summary, data, artifacts=[_capture_artifact(rec.path)])

    @_target_op
    def signal_measure(
        self,
        name: str,
        signals: list[str],
        quantities: list[str] | None = None,
        capture: str | None = None,
        start_s: float | None = None,
        end_s: float | None = None,
        duration_s: float = 0.1,
        sample_rate_hz: int | None = None,
        trigger: str | None = None,
        edge: str = "rising",
        pre_trigger_s: float = 0.0,
        timeout_s: float = 10.0,
        *,
        progress: Progress | None = None,
    ) -> Result:
        """Measure wired signals: frequency, period, duty cycle, pulse widths, edges, levels.

        On a fresh capture (recorded as by ``signal_capture``), or with ``capture`` on the file
        of an earlier one. ``start_s`` and ``end_s`` narrow the window (times in the capture,
        0 at the trigger); ``quantities`` picks some (default: all).
        """
        wanted = list(quantities or QUANTITIES)
        for q in wanted:
            if q not in QUANTITIES:
                raise InvalidArgument(f"unknown quantity '{q}'", available=list(QUANTITIES))
        rec, fresh = self._signal_source(
            name, signals, capture, duration_s, sample_rate_hz, trigger, edge, pre_trigger_s, timeout_s, progress
        )
        start, end = rec.window(start_s, end_s)
        keys = [k for q in wanted for k in QUANTITIES[q]]
        measured = {}
        for s in signals:
            m = measure(rec.rows, rec.names.index(s), start, end)
            measured[s] = {k: m[k] for k in keys}
        data = {"signals": measured, "start_s": start, "end_s": end, "file": str(rec.path)}
        summary = f"{name}: " + "; ".join(describe_measure(s, measured[s]) for s in signals)
        return Result.success(summary, data, artifacts=[_capture_artifact(rec.path)] if fresh else [])

    @_target_op
    def signal_decode(
        self,
        name: str,
        decoders: list[dict[str, Any]],
        capture: str | None = None,
        start_s: float | None = None,
        end_s: float | None = None,
        max_frames: int = 100,
        duration_s: float = 0.1,
        sample_rate_hz: int | None = None,
        trigger: str | None = None,
        edge: str = "rising",
        pre_trigger_s: float = 0.0,
        timeout_s: float = 10.0,
        *,
        progress: Progress | None = None,
    ) -> Result:
        """Decode protocols (UART, SPI, ...) on wired signals into timestamped frames.

        Each decoder names its protocol and maps the protocol's lines to signals, e.g.
        ``{"protocol": "uart", "rx": "UART_TX", "baud": 115200}``. On a fresh capture of
        those signals or on an earlier ``capture``, between ``start_s`` and ``end_s``; each
        decoder returns at most ``max_frames`` frames and counts the rest.
        """
        if max_frames < 0:
            raise InvalidArgument("max_frames must not be negative")
        built = build_decoders(decoders)
        signals = decoded_signals(built)
        rec, fresh = self._signal_source(
            name, signals, capture, duration_s, sample_rate_hz, trigger, edge, pre_trigger_s, timeout_s, progress
        )
        start, end = rec.window(start_s, end_s)
        lines = {s: Line(rec.changes(s, start, end), end) for s in signals}
        decoded = {d.name: d.run(lines, max_frames) for d in built}
        data = {"decoded": decoded, "start_s": start, "end_s": end, "file": str(rec.path)}
        summary = f"{name}: " + "; ".join(d.describe(decoded[d.name]) for d in built)
        return Result.success(summary, data, artifacts=[_capture_artifact(rec.path)] if fresh else [])

    def _signal_source(
        self,
        name: str,
        signals: list[str],
        capture: str | None,
        *recording: Any,
    ) -> tuple[Recording, bool]:
        """A fresh recording of ``signals`` (``recording``: the arguments of ``signal_capture``
        after them), or the earlier ``capture`` that holds them; whether it is fresh."""
        if capture is None:
            return self._record_signals(name, signals, *recording)[0], True
        _check_signals(signals)
        self.targets.get(name)
        directory = self.state_dir / "captures" / name
        path = directory / Path(capture).name
        if not path.is_file() or (Path(capture).name != capture and Path(capture).resolve() != path.resolve()):
            recent = sorted((p.name for p in directory.glob("*.csv")), reverse=True)[:10] if directory.is_dir() else []
            raise InvalidArgument(
                f"{name}: no capture '{capture}'", available=recent, hint="give the file a signal tool returned"
            )
        rec = Recording.load(path)
        for s in signals:
            if s not in rec.names:
                raise InvalidArgument(f"capture {path.name} has no signal '{s}'", available=rec.names)
        return rec, False

    def _record_signals(
        self,
        name: str,
        signals: list[str],
        duration_s: float,
        sample_rate_hz: int | None,
        trigger: str | None,
        edge: str,
        pre_trigger_s: float,
        timeout_s: float,
        progress: Progress | None,
    ) -> tuple[Recording, list[int], Capture]:
        """Record ``signals`` (and the ``trigger`` signal) into a CSV file in the state
        directory; the recording, the analyzer channel of each signal and what the analyzer
        reported (its own file is gone)."""
        _check_signals(signals)
        if not 0 < duration_s <= _MAX_CAPTURE_S:
            raise InvalidArgument(f"duration_s must be above 0 and at most {_MAX_CAPTURE_S:g} s")
        if edge not in ("rising", "falling"):
            raise InvalidArgument(f"unknown edge '{edge}'", available=["rising", "falling"])
        rt = self._runtime(name)
        names = list(signals) + ([trigger] if trigger and trigger not in signals else [])
        channels = logic_channels(rt.target, names)
        spec: Trigger | None = None
        if trigger:
            spec = {"channel": channels[names.index(trigger)], "edge": edge, "pre_s": pre_trigger_s,
                    "timeout_s": timeout_s}
        analyzer = self._capability(rt, "logic")
        with heartbeat(progress, f"{name}: capturing {', '.join(names)}", interval=self.progress_interval):
            capture = analyzer.capture(channels, duration_s, sample_rate_hz, spec)
        rows = read_capture(capture)
        end = capture.start_s + capture.duration_s
        directory = self.state_dir / "captures" / name
        path = directory / f"signals-{time.strftime('%Y%m%d-%H%M%S')}-{time.time_ns() % 1_000_000:06d}.csv"
        write_capture(rows, names, path, end)
        Path(capture.path).unlink(missing_ok=True)
        return Recording(names, rows, capture.start_s, end, path), channels, capture

    # -- console -----------------------------------------------------------------------
    @_target_op
    def console_send(self, name: str, data: str, newline: bool = True) -> Result:
        """Send text; with ``newline`` the profile's ``eol`` (default carriage return) is added."""
        rt = self._runtime(name)
        console = self._capability(rt, "console")
        eol = str(rt.target.profile.capabilities["console"].params.get("eol", "\r"))
        rt.state = None
        self._mark_outputs(rt)
        console.send(data + (eol if newline else ""))
        return Result.success(f"{name}: sent {len(data)} character(s)", {"console_cursor": rt.console_mark})

    @_target_op
    def console_read(self, name: str, since: int | None = None, max_chars: int = 4000) -> Result:
        """Output after cursor ``since`` (default: since the previous read), at most the last
        ``max_chars`` characters."""
        rt = self._runtime(name)
        console = self._capability(rt, "console")
        chunk = console.read(since if since is not None else rt.read_end)
        rt.read_end = chunk.end
        text = chunk.text[-max_chars:] if max_chars > 0 else chunk.text
        data = {
            "text": text,
            "start": chunk.start,
            "end": chunk.end,
            "truncated": len(chunk.text) - len(text),
            "dropped": chunk.dropped,
        }
        warnings = [f"{chunk.dropped} character(s) were lost to the buffer limit"] if chunk.dropped else []
        return Result.success(f"{name}: {len(chunk.text)} character(s) of console output", data, warnings=warnings)

    @_target_op
    def console_expect(
        self,
        name: str,
        pattern: str,
        timeout_s: float = 5.0,
        since: int | None = None,
        *,
        progress: Progress | None = None,
    ) -> Result:
        """Wait for a regex in the console output. Without ``since`` the search starts after the
        last reset, flash, send or match, whichever is latest."""
        rt = self._runtime(name)
        console = self._capability(rt, "console")
        start = since if since is not None else max(rt.console_mark, rt.expect_end)
        with heartbeat(progress, f"{name}: waiting for {pattern!r}", interval=self.progress_interval):
            m = console.expect(pattern, timeout_s, since=start)
        rt.expect_end = m.end
        return Result.success(
            f"{name}: matched {m.text.strip()[:80]!r}", {"match": m.text, "groups": m.groups, "end": m.end}
        )

    # -- GPIO --------------------------------------------------------------------------
    @_target_op
    def gpio_set(self, name: str, signal: str, level: str, pulse_s: float | None = None) -> Result:
        """Drive a wired signal ``high`` or ``low``, or ``release`` it. It stays driven until it is
        released or the lease ends. ``pulse_s``: only for that long, e.g. to press a button; then it is
        released, or gets the other level if its adapter can't release a line."""
        if level not in _GPIO_LEVELS:
            raise InvalidArgument(f"unknown level '{level}'", available=list(_GPIO_LEVELS))
        if pulse_s is not None and (level == "release" or not 0 < pulse_s <= _MAX_PULSE_S):
            raise InvalidArgument(f"pulse_s goes with high or low and must be above 0 and at most {_MAX_PULSE_S:g} s")
        rt = self._runtime(name)
        line = gpio_line(rt.target, signal)
        gpio = self._capability(rt, "gpio")
        rt.state = None
        warnings = self._mark_outputs(rt)  # it may start the target
        high = level == "high"
        data = {"signal": signal, "line": line, "level": level, "pulse_s": pulse_s, "console_cursor": rt.console_mark}
        if level == "release":
            if not gpio.release(line):
                raise NotSupported(f"{signal}: its adapter can't release a line; set it high or low")
            return Result.success(f"{name}: {signal} released", data, warnings=warnings)
        if pulse_s is None:
            gpio.drive(line, high)
            return Result.success(f"{name}: {signal} driven {level}", data, warnings=warnings)
        try:
            gpio.drive(line, high)
            time.sleep(pulse_s)
        finally:
            released = gpio.release(line)
            if not released:
                gpio.drive(line, not high)
        after = "released" if released else ("low" if high else "high")
        return Result.success(f"{name}: {signal} {level} for {pulse_s:g} s, then {after}", {**data, "then": after},
                              warnings=warnings)

    @_target_op
    def gpio_get(self, name: str, signal: str) -> Result:
        """Whether a wired signal is ``high`` or ``low`` right now."""
        rt = self._runtime(name)
        line = gpio_line(rt.target, signal)
        high = self._capability(rt, "gpio").read(line)
        if high is None:
            raise NotSupported(f"{signal}: its adapter can't read a line")
        level = "high" if high else "low"
        return Result.success(f"{name}: {signal} is {level}", {"signal": signal, "line": line, "level": level})

    # -- CAN ---------------------------------------------------------------------------
    @_target_op
    def can_send(
        self,
        name: str,
        frames: list[str],
        count: int = 1,
        interval_ms: float = 0.0,
        *,
        progress: Progress | None = None,
    ) -> Result:
        """Send the frames (as text, see ``parse_frame``) ``count`` times, one every
        ``interval_ms`` (0: as fast as the bus takes them)."""
        parsed = [parse_frame(f) for f in frames]
        total = len(parsed) * count
        if total < 1 or interval_ms < 0:
            raise InvalidArgument("can_send needs at least one frame, a count above 0 and no negative interval")
        if total * interval_ms / 1000 > _MAX_CAN_S:
            raise InvalidArgument(f"this would send for more than {_MAX_CAN_S:g} s; send in several calls")
        rt = self._runtime(name)
        bus = self._capability(rt, "can")
        rt.state = None
        self._mark_outputs(rt)
        start = time.monotonic()
        with heartbeat(progress, f"{name}: sending {total} CAN frame(s)", interval=self.progress_interval):
            for i in range(total):
                if interval_ms and (left := start + i * interval_ms / 1000 - time.monotonic()) > 0:
                    time.sleep(left)
                bus.send(parsed[i % len(parsed)])
        duration = time.monotonic() - start
        data = {"sent": total, "duration_s": round(duration, 4), "can_cursor": rt.can_mark}
        return Result.success(f"{name}: sent {total} CAN frame(s) in {duration:.3g} s", data)

    @_target_op
    def can_read(
        self, name: str, since: int | None = None, match: list[str] | None = None, max_frames: int = 100
    ) -> Result:
        """Frames received after cursor ``since`` (default: since the previous read), those that
        match one of the patterns ``match``: how many per identifier, and the last ``max_frames``."""
        wanted = [FrameFilter(m) for m in match or []]
        rt = self._runtime(name)
        chunk = self._capability(rt, "can").read(since if since is not None else rt.can_read_end)
        rt.can_read_end = chunk.end
        found = [f for f in chunk.frames if not wanted or any(w.matches(f) for w in wanted)]
        shown = found[-max_frames:] if max_frames > 0 else []
        data = {
            "frames": [{"t": round(f.t, 6), "frame": str(f)} for f in shown],
            "counts": dict(sorted(Counter(f.id_text for f in found).items())),
            "truncated": len(found) - len(shown),
            "start": chunk.start,
            "end": chunk.end,
            "dropped": chunk.dropped,
            "error_frames": chunk.errors,
        }
        warnings = [f"{chunk.dropped} frame(s) were lost to the buffer limit"] if chunk.dropped else []
        return Result.success(f"{name}: {len(found)} CAN frame(s)", data, warnings=warnings)

    @_target_op
    def can_expect(
        self,
        name: str,
        frame: str,
        timeout_s: float = 5.0,
        since: int | None = None,
        *,
        progress: Progress | None = None,
    ) -> Result:
        """Wait for a frame that matches the pattern ``frame``. Without ``since`` the search
        starts after the last send, reset, flash or match, whichever is latest."""
        wanted = FrameFilter(frame)
        rt = self._runtime(name)
        bus = self._capability(rt, "can")
        with heartbeat(progress, f"{name}: waiting for CAN frame {frame}", interval=self.progress_interval):
            found, end = bus.expect(wanted, timeout_s, max(rt.can_mark, rt.can_expect_end) if since is None else since)
        rt.can_expect_end = end
        return Result.success(f"{name}: received {found}", {"frame": str(found), "t": round(found.t, 6), "end": end})

    # -- states ------------------------------------------------------------------------
    @_target_op
    def ensure_state(
        self, name: str, state: str, force: bool = False, *, progress: Progress | None = None
    ) -> Result:
        """Run the steps of a state from the target profile. If the target reached this state
        and nothing was done to it since, nothing runs (unless ``force``)."""
        rt = self._runtime(name)
        steps = rt.target.profile.states.get(state)
        if steps is None:
            raise InvalidArgument(f"{name} has no state '{state}'", available=sorted(rt.target.profile.states))
        if rt.state == state and not force:
            return Result.success(f"{name}: already in state '{state}'", {"state": state, "skipped": True, "steps": []})
        parsed = [parse_step(step) for step in steps]
        done: list[dict[str, Any]] = []
        warnings: list[str] = []
        artifacts = []
        for i, (step, args) in enumerate(parsed):
            message = f"{name}: {state} step {i + 1}/{len(parsed)}: {step}"
            report_progress(progress, i, len(parsed), message)
            with heartbeat(progress, message, step=i, total=len(parsed), interval=self.progress_interval):
                result = self._run_step(rt, step, args)
            done.append({"step": step, "ok": result.ok, "summary": result.summary, "skipped": _skipped(result)})
            warnings += result.warnings
            artifacts += result.artifacts
            if not result.ok:
                error = {**(result.error or {})}
                error["details"] = {**error.get("details", {}), "state": state, "failed_step": step, "steps": done}
                return Result(
                    ok=False,
                    summary=f"{name}: state '{state}' failed at {step}: {result.summary}",
                    error=error,
                    artifacts=artifacts,
                    warnings=warnings,
                )
        rt.state = state
        report_progress(progress, len(parsed), len(parsed), f"{name}: in state '{state}'")
        ran = [d["step"] for d in done if not d["skipped"]]
        summary = f"{name}: in state '{state}' ({len(ran)}/{len(done)} steps ran)"
        return Result.success(
            summary, {"state": state, "skipped": False, "steps": done}, artifacts=artifacts, warnings=warnings
        )

    def _run_step(self, rt: TargetRuntime, step: str, args: Any) -> Result:
        name, opts = rt.target.name, args if isinstance(args, dict) else {}
        if step == "build":
            return self.build(name, opts.get("variant"))
        if step == "flash":
            return self.flash(name, opts.get("image"), slot=opts.get("slot"))
        if step == "flash.ensure_image":
            return self._ensure_image(rt, opts.get("image"), opts.get("slot"))
        if step.startswith("reset."):
            return self.reset(name, step.split(".", 1)[1])
        if step == "console.send":
            data = args if isinstance(args, str) else str(opts.get("data", ""))
            return self.console_send(name, data, bool(opts.get("newline", True)))
        if step == "console.expect":
            pattern = args if isinstance(args, str) else str(opts.get("pattern", ""))
            return self.console_expect(name, pattern, float(opts.get("timeout", 5.0)))
        if step == "gpio.set":
            if not opts.get("signal") or not opts.get("level"):
                raise ConfigError(f"{name}: state step gpio.set needs a signal and a level")
            pulse = opts.get("pulse")
            return self.gpio_set(name, str(opts["signal"]), str(opts["level"]), None if pulse is None else float(pulse))
        if step == "device.wait":
            op = args if isinstance(args, str) else opts.get("op")
            if not op:
                raise ConfigError(f"{name}: state step device.wait needs an op")
            return self.device_wait(
                name, str(op), opts.get("args"), opts.get("via"), float(opts.get("timeout", 20.0)),
                float(opts.get("interval", 0.5)),
            )
        raise ConfigError(f"unknown state step '{step}'")

    @_guarded
    def _ensure_image(self, rt: TargetRuntime, image: str | None, slot: str | None) -> Result:
        path, _, base = self._flash_image(rt, image, slot)
        if port := self._tool_port(rt, "flash"):
            rt.close_sessions_on({port})
        if self._capability(rt, "flash").matches(path, base_address=base) is True:
            return Result.success(f"{rt.target.name}: {path.name} already on target", {"skipped": True})
        return self.flash(rt.target.name, image, slot=slot)

    # -- runtime helpers ---------------------------------------------------------------
    def _capability(self, rt: TargetRuntime, kind: str) -> Any:
        """Instantiate (or reuse) the session that provides ``kind`` and return its capability."""
        spec = rt.target.profile.capabilities.get(kind)
        if spec is None:
            raise NotSupported(
                f"{rt.target.name} has no '{kind}' capability", available=sorted(rt.target.profile.capabilities)
            )
        base_kind = spec.via or kind
        base = rt.target.profile.capabilities.get(base_kind)
        if base is None or base.via:
            raise ConfigError(f"{rt.target.name}: capability '{kind}' has an invalid via '{spec.via}'")
        if base.resource:
            self._power_on_demand(rt, base.resource)
        sel = self._select_capability(rt.target, base_kind)
        if sel.implementation is None:
            raise NoDriverAvailable(base_kind, sel.rejections)
        impl = sel.implementation
        res_name = rt.target.profile.resource_name(base.resource) if base.resource else None
        config = _capability_config(rt.target, base)
        session = rt.sessions.get_or_create((impl.name, res_name or base_kind), lambda: impl.cls(config, self.ctx))
        capability = session.capability(kind)
        rt.opened[kind] = capability
        return capability

    def _power_on_demand(self, rt: TargetRuntime, ref: str) -> None:
        """Switch on the outlets of a bench resource powered on demand (decisions 0007 and 0015),
        unless this runtime did already, and wait until the resource is present; they go off again
        after its ``idle_off`` without use, or when the lease ends. An outlet that the ``power``
        operation switched off stays off."""
        name, res = rt.target.resource(ref)
        if res is None or res.power is None or name in rt.present or rt.held_off.intersection(res.power.switches):
            return
        power = res.power
        started = time.monotonic()
        opened: dict[str, tuple[Any, Any]] = {}
        switched: list[str] = []  # these were off

        def undo() -> None:
            try:
                for outlet in reversed(switched):
                    opened[outlet][1].set(False)
            finally:
                for session, _ in opened.values():
                    session.close()

        try:
            for outlet in power.switches:
                if outlet in rt.on_demand:
                    continue
                opened[outlet] = open_switch(outlet, rt.target.bench.resources[outlet], self.registry, self.ctx)
                switch = opened[outlet][1]
                if switch.state() is not True:
                    switched.append(outlet)
                    switch.set(True)
            if switched:
                time.sleep(power.settle)
            back = wait_until_present({name: res}, self.registry, self.ctx, power.timeout)[name]
        except BaseException:
            undo()
            raise
        outlets = " and ".join(switched or power.switches)
        if back["after_s"] is None:
            undo()
            raise ResourceUnavailable(
                f"{name}: switched on at {outlets}, but not present within {power.timeout:g} s: {back['detail']}",
                resource=name, outlets=power.switches,
                hint="check the outlet and the instrument; bench_status shows what is missing",
            )
        for outlet, (session, switch) in opened.items():
            rt.on_demand[outlet] = OnDemand(set(), session, switch, power.idle_off)
        for outlet in power.switches:
            entry = rt.on_demand[outlet]
            entry.resources.add(name)
            entry.idle_off = max(entry.idle_off, power.idle_off) if entry.idle_off and power.idle_off else None
        rt.present.add(name)
        if switched:
            notes = getattr(self._local, "notes", None)
            if notes is not None:
                notes.append(f"{name}: switched on at {outlets}, present after {time.monotonic() - started:.1f} s")
        self._start_reaper()

    def switch_off_unused(self) -> tuple[list[str], list[str]]:
        """Switch off the outlets of resources powered on demand that are on although no target that
        needs them is leased, as after a restart of the server or of its host. For a server's start.
        Returns the outlets switched off, and problems."""
        done, problems = [], []
        for bench in self.profiles.benches.values():
            powered = [r.power for r in bench.resources.values() if r.power]
            for outlet in dict.fromkeys(s for power in powered for s in power.switches):
                try:
                    lease = self.leases.acquire([f"resource:{bench.bench}/{outlet}"], self.holder)
                except TargetBusy:
                    continue
                try:
                    session, switch = open_switch(outlet, bench.resources[outlet], self.registry, self.ctx)
                    try:
                        if switch.state() is True:
                            switch.set(False)
                            done.append(outlet)
                    finally:
                        session.close()
                except EmbeddedRigError as err:
                    problems.append(f"{outlet}: {err}")
                finally:
                    lease.release()
        return done, problems

    def _health_interface(self, rt: TargetRuntime, wait_s: float | None) -> str | None:
        """The interface to ask whether the device is up, looked up before anything is done to it;
        ``None`` without ``wait_s``."""
        if wait_s is None:
            return None
        if wait_s <= 0:
            raise InvalidArgument("wait_s must be more than 0")
        profile = rt.target.profile
        found = [n for n, i in profile.interfaces.items() if i.params.get("health")]
        if not found:
            raise NotSupported(
                f"{rt.target.name}: no interface has a health request to wait for",
                hint="add health (e.g. health: /api/version) to an interface in the target profile",
            )
        return profile.default_interface if profile.default_interface in found else found[0]

    def _wait_until_up(
        self, rt: TargetRuntime, iface: str, wait_s: float, since: float, done: str, progress: Progress | None
    ) -> dict[str, Any]:
        """Ask the interface's health request until it is answered, at most ``wait_s`` seconds after
        ``since``, when the reset, flash or power on was over. All requests go out after that, on
        connections of their own, so no answer is from before it. ``done`` starts the error."""
        attempts = 0
        with heartbeat(progress, f"{rt.target.name}: waiting until {iface} answers", interval=self.progress_interval):
            while True:
                left = since + wait_s - time.monotonic()
                attempts += 1
                up, detail = self._interface(rt, iface).transport.health(max(left, 0.1))
                after = time.monotonic() - since
                if up:
                    return {"interface": iface, "after_s": round(after, 3), "attempts": attempts}
                if after + _HEALTH_INTERVAL_S > wait_s:
                    raise OperationTimeout(
                        f"{done}, but {iface} did not answer within {wait_s:g} s ({attempts} attempts): {detail}",
                        interface=iface, attempts=attempts,
                    )
                time.sleep(_HEALTH_INTERVAL_S)

    @contextmanager
    def _flash_tool(self, rt: TargetRuntime, kind: str) -> Iterator[tuple[Any, list[str]]]:
        """The ``flash`` or ``reset`` capability and a list of warnings, with the outputs marked
        before it is used. A tool that works over a serial port needs the port to itself: the
        console and interfaces on it are closed first, and the outputs marked once the tool is
        done, also when it failed."""
        port = self._tool_port(rt, kind)
        if port is None:
            tool = self._capability(rt, kind)
            yield tool, self._mark_outputs(rt)
            return
        warnings = [f"close: {e}" for e in rt.close_sessions_on({port})]
        console = rt.target.profile.capabilities.get("console")
        shared = bool(console and console.resource and rt.target.resource(console.resource)[0] == port)
        tool = None
        try:
            tool = self._capability(rt, kind)
            yield tool, warnings
        finally:
            if shared and tool is not None:  # a chip's own USB port is away while the chip restarts
                wait_until_present({port: rt.target.resource(port)[1]}, self.registry, self.ctx, _PORT_BACK_S)
            warnings += self._mark_outputs(rt)
        if shared:
            warnings.append(f"the {kind} tool had the console's port: output until it was done is not captured")

    def _tool_port(self, rt: TargetRuntime, kind: str) -> str | None:
        """The serial port the capability's tool works over (e.g. a UART bootloader's), if it does."""
        caps = rt.target.profile.capabilities
        spec = caps.get(kind)
        base = caps.get(spec.via) if spec and spec.via else spec
        name, res = rt.target.resource(base.resource) if base and base.resource else (None, None)
        return name if res is not None and res.type == "serial_port" else None

    def _mark_outputs(self, rt: TargetRuntime) -> list[str]:
        """Remember where console output and CAN frames start before an action that triggers some.

        Opens the console and the CAN bus if the target has them, so nothing of it is lost.
        """
        warnings = []
        if "console" in rt.target.profile.capabilities:
            try:
                rt.console_mark = self._capability(rt, "console").cursor
            except EmbeddedRigError as err:
                warnings.append(f"console not captured: {err}")
        if "can" in rt.target.profile.capabilities:
            try:
                rt.can_mark = self._capability(rt, "can").cursor
            except EmbeddedRigError as err:
                warnings.append(f"CAN not captured: {err}")
        return warnings

    def _resolve_image(self, rt: TargetRuntime, image: str | None, kind: str = "flash") -> Path:
        declared: dict[str, Path] = {}
        if "build" in rt.target.profile.capabilities:
            try:
                declared = self._capability(rt, "build").artifacts()
            except EmbeddedRigError:
                declared = {}
        known = {**declared, **rt.artifacts}
        if image is not None:
            path = known.get(image) or Path(image).expanduser()
            if not path.is_file():
                raise InvalidArgument(f"image '{image}' not found", artifacts=sorted(known))
            return path.resolve()
        spec = rt.target.profile.capabilities.get(kind)
        preferred = spec.params.get("image") if spec else None
        for key in ([preferred] if preferred else []) + list(_IMAGE_ARTIFACTS):
            if key in known and known[key].is_file():
                return known[key]
        raise InvalidArgument(
            f"{rt.target.name}: no image to {kind}; run build first or pass image", artifacts=sorted(known)
        )

    def _flash_image(
        self, rt: TargetRuntime, image: str | None, slot: str | None
    ) -> tuple[Path, str | None, int | None]:
        """The image to flash, its slot and the address there (both ``None`` without slots). A raw
        binary that names no slot, by argument or file name, is refused: it could land in another
        core's. ELF and HEX files carry their addresses."""
        spec = rt.target.profile.capabilities.get("flash")
        slots = spec.slots if spec else {}
        if slot is not None and slot not in slots:
            raise InvalidArgument(f"{rt.target.name} has no flash slot '{slot}' (slots: {', '.join(sorted(slots)) or 'none'})", available=sorted(slots))
        if image is None and slot is None and len(slots) > 1:
            raise InvalidArgument(f"{rt.target.name} has several flash slots: name one ({', '.join(sorted(slots))})",
                                  available=sorted(slots))
        if image is None and slots:
            image = slots[slot or next(iter(slots))].image
        path = self._resolve_image(rt, image)
        if not slots:
            return path, None, None
        if slot is None and len(slots) == 1:
            slot = next(iter(slots))
        elif slot is None:
            same = [n for n, s in slots.items() if s.image and self._slot_file(rt, s.image) == path.name]
            slot = same[0] if len(same) == 1 else None
        if slot is None:
            if path.suffix.lower() == ".bin":
                raise InvalidArgument(
                    f"{rt.target.name}: {path.name} is a raw binary, and the target has several flash slots: "
                    f"name the one it is for ({', '.join(sorted(slots))})", available=sorted(slots),
                )
            return path, None, None
        return path, slot, slots[slot].base_address

    def _slot_file(self, rt: TargetRuntime, image: str) -> str:
        return (self._artifact_path(rt.target, image) or Path(image)).name

    def _write_log(self, name: str, kind: str, text: str) -> Path:
        directory = self.state_dir / "logs" / name
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / f"{kind}-{time.strftime('%Y%m%d-%H%M%S')}-{time.time_ns() % 1_000_000:06d}.log"
        path.write_text(text)
        return path

    # -- device interfaces -------------------------------------------------------------
    @_target_op
    def device_call(
        self,
        name: str,
        op: str,
        args: dict[str, Any] | None = None,
        via: str | None = None,
        timeout_s: float | None = None,
    ) -> Result:
        """Run a command or read from the device API on one interface (default: the target's
        default interface). Arguments and the result are checked against the schemas."""
        iface, result = self._call_operation(self._runtime(name), op, args, via, timeout_s)
        preview = json.dumps(result, default=str)
        preview = preview if len(preview) <= 120 else preview[:117] + "..."
        return Result.success(f"{name}: {op} via {iface}: {preview}", {"op": op, "via": iface, "result": result})

    def operation_args(self, name: str, op: str) -> dict[str, dict[str, Any]]:
        """The schema of each argument of a device API operation; empty for one the target doesn't have."""
        api = self.targets.get(name).api if name in self.targets.names() else None
        operation = api.operations.get(op) if api else None
        return dict(operation.args) if operation else {}

    @_target_op
    def device_wait(
        self,
        name: str,
        op: str,
        args: dict[str, Any] | None = None,
        via: str | None = None,
        timeout_s: float = 20.0,
        interval_s: float = 0.5,
    ) -> Result:
        """Repeat a device API read or command every ``interval_s`` seconds until the device
        answers it, for at most ``timeout_s`` seconds: after a boot, say, when the console reports
        ready before the network is up. Retried are a device that isn't reachable, doesn't
        answer in time or reports an error; a bad operation or argument fails at once. The last
        request can run over ``timeout_s`` by the interface's own timeout. Fails with ``timeout``."""
        if timeout_s <= 0 or interval_s <= 0:
            raise InvalidArgument("timeout_s and interval_s must be more than 0")
        rt = self._runtime(name)
        started = time.monotonic()
        attempts = 0
        while True:
            attempts += 1
            try:
                iface, result = self._call_operation(rt, op, args, via)
                break
            except (ResourceUnavailable, OperationTimeout, DeviceError) as err:
                if time.monotonic() - started + interval_s > timeout_s:
                    raise OperationTimeout(
                        f"{name}: {op} not answered within {timeout_s:g} s ({attempts} attempts): {err}",
                        op=op, attempts=attempts, last_error=err.code,
                    ) from None
                time.sleep(interval_s)
        waited = round(time.monotonic() - started, 3)
        return Result.success(
            f"{name}: {op} via {iface} answered after {waited:g} s ({attempts} attempt{'s' * (attempts > 1)})",
            {"op": op, "via": iface, "result": result, "attempts": attempts, "waited_s": waited},
        )

    def _call_operation(
        self, rt: TargetRuntime, op: str, args: dict[str, Any] | None, via: str | None, timeout: float | None = None
    ) -> tuple[str, Any]:
        operation = self._operation(rt.target, op)
        if operation.kind not in (OperationKind.COMMAND, OperationKind.READ):
            raise InvalidArgument(f"'{op}' is an {operation.kind.value} operation; use device_events for events")
        args = validate_args(operation.args_schema(), args or {}, op)
        iface, binding = resolve_binding(operation, via, rt.target.profile.default_interface)
        if operation.kind is OperationKind.COMMAND:
            binding = {"retry": False, **binding}  # a command whose answer is lost may have run
        raw = self._interface(rt, iface).protocol.call(binding, args, timeout)
        return iface, check_result(operation.result, raw, op)

    # -- software update ---------------------------------------------------------------
    @_target_op
    def device_update(
        self, name: str, image: str | None = None, version: str | None = None, *, progress: Progress | None = None
    ) -> Result:
        """Update the device through its own update path (the ``update`` capability), from
        prepare to the version check. ``image``: an artifact name or a path (default: the
        update's ``image`` artifact of the last build). ``version``: what the device must run
        afterwards; without it the new version is reported but not compared."""
        rt = self._runtime(name)
        path = self._resolve_image(rt, image, "update")
        updater, iface = self._updater(rt)
        content = path.read_bytes()
        rt.state = None
        warnings = self._mark_outputs(rt)
        last = -1.0

        def on_progress(phase: str, fraction: float, message: str) -> None:
            nonlocal last
            value = UPDATE_PHASES.index(phase) + min(max(fraction, 0.0), 0.99)
            if value > last:
                last = value
                report_progress(progress, value, len(UPDATE_PHASES), f"{name}: {message}")

        report = updater.update(UpdateImage(path, len(content), zlib.crc32(content), version), _UpdateDevice(self, rt, iface), on_progress)
        data = {
            "image": str(path),
            "via": iface,
            "old_version": report.old_version,
            "new_version": report.new_version,
            "expected_version": report.expected_version,
            "phases_s": report.phase_durations_s,
        }
        if not report.ok:
            raise UpdateFailed(
                f"{name}: update failed in {report.failed_phase}: {report.detail}",
                failed_phase=report.failed_phase,
                reason=report.detail,
                device_state=report.device_state,
                **data,
            )
        warnings += report.warnings
        if report.expected_version is None:
            warnings.append("no version given or found in the image, so the new version was not compared")
        elif report.old_version == report.expected_version and not report.proven:
            warnings.append(
                f"the device ran {report.old_version} before too: an image its bootloader rejected, "
                "with the old one booted again, would look the same"
            )
        took = sum(report.phase_durations_s.values())
        summary = f"{name}: updated {report.old_version or '?'} -> {report.new_version or '?'} in {took:.1f} s"
        return Result.success(summary, data, warnings=warnings)

    @_target_op
    def image_info(self, name: str, image: str | None = None) -> Result:
        """Size, CRC-32 and the version an update image names (if the target's updater can
        tell, e.g. through ``image_version``). ``image``: as for ``device_update``."""
        rt = self._runtime(name)
        path = self._resolve_image(rt, image, "update")
        content = path.read_bytes()
        version = self._updater(rt)[0].image_version(content) if "update" in rt.target.profile.capabilities else None
        data = {"image": str(path), "size": len(content), "crc32": zlib.crc32(content), "version": version}
        return Result.success(f"{name}: {path.name} is version {version or 'unknown'}", data)

    @_target_op
    def update_status(self, name: str) -> Result:
        """The version the device runs and the update state it reports."""
        rt = self._runtime(name)
        updater, iface = self._updater(rt)
        status = updater.status(_UpdateDevice(self, rt, iface))
        return Result.success(f"{name}: running {status.get('version') or 'an unknown version'}", {"via": iface, **status})

    def _updater(self, rt: TargetRuntime) -> tuple[Updater, str]:
        t = rt.target
        spec = t.profile.capabilities.get("update")
        if spec is None:
            raise NotSupported(f"{t.name} has no 'update' capability", available=sorted(t.profile.capabilities))
        sel = self._select_capability(t, "update")
        if sel.implementation is None:
            raise NoDriverAvailable("update", sel.rejections)
        impl = sel.implementation
        iface = spec.params.get("interface") or t.profile.default_interface
        if not iface:
            raise ConfigError(f"{t.name}: the update capability names no interface and there is no default")
        updater = rt.sessions.get_or_create(("updater", impl.name), lambda: impl.cls(_capability_config(t, spec), self.ctx))
        return updater, str(iface)

    @_target_op
    def iface_list(self, name: str) -> Result:
        """Open every device interface and report whether the device answers on it
        (``reachable``: ``None`` when the interface has no way to tell)."""
        rt = self._runtime(name)
        out: dict[str, Any] = {}
        for iface in rt.target.profile.interfaces:
            info = self._describe_interface(rt.target, iface)
            try:
                opened = self._interface(rt, iface)
            except EmbeddedRigError as err:
                info.update(open=False, reachable=False, detail=str(err))
            else:
                health = getattr(opened.transport, "health", None)
                reachable, detail = health() if health is not None else (opened.transport.is_open, "")
                info.update(open=opened.transport.is_open, reachable=reachable, detail=detail)
            out[iface] = info
        reachable = [k for k, v in out.items() if v["reachable"]]
        summary = f"{name}: {len(reachable)}/{len(out)} interface(s) reachable ({', '.join(reachable) or 'none'})"
        return Result.success(summary, {"interfaces": out, "default": rt.target.profile.default_interface})

    @_target_op
    def device_events(
        self, name: str, op: str | None = None, via: str | None = None, since: int | None = None
    ) -> Result:
        """Events the device sent on its own (e.g. measurements), after cursor ``since``
        (default: since the previous call). Collecting starts when the interface is opened:
        by the first call, or by any operation on that interface."""
        rt = self._runtime(name)
        t = rt.target
        events_ops = {o.name: o for o in (t.api.operations.values() if t.api else []) if o.kind is OperationKind.EVENT}
        if op is not None:
            operation = self._operation(t, op)
            if operation.kind is not OperationKind.EVENT:
                raise InvalidArgument(f"'{op}' is not an event", available=sorted(events_ops))
            iface = resolve_binding(operation, via, t.profile.default_interface)[0]
        else:
            ifaces = sorted({i for o in events_ops.values() for i in o.bindings if i in t.profile.interfaces})
            if via is None and not ifaces:
                raise NotSupported(f"{name} declares no events on any interface")
            iface = via or ifaces[0]
        events, end = self._interface(rt, iface).protocol.events(rt.event_end.get(iface) if since is None else since)
        rt.event_end[iface] = end
        out = []
        for e in events:
            if op is not None and e.name != op:
                continue
            schema = events_ops[e.name].result if e.name in events_ops else None
            data = coerce(e.data, schema) if schema else e.data
            out.append({"name": e.name, "data": data, "cursor": e.cursor, "time": e.timestamp})
        return Result.success(f"{name}: {len(out)} event(s) via {iface}", {"via": iface, "events": out, "end": end})

    @_target_op
    def iface_send(self, name: str, iface: str, data: str, hex: bool = False) -> Result:
        """Raw bytes on a stream interface (``data`` as text, or as hex with ``hex``)."""
        protocol = self._stream_protocol(self._runtime(name), iface)
        try:
            payload = bytes.fromhex(data) if hex else data.encode()
        except ValueError as exc:
            raise InvalidArgument(f"not hex: {exc}") from exc
        protocol.raw_send(payload)
        return Result.success(f"{name}: sent {len(payload)} byte(s) on {iface}", {"bytes": len(payload)})

    @_target_op
    def iface_receive(self, name: str, iface: str, timeout_s: float = 1.0, since: int | None = None) -> Result:
        """Raw text received on a stream interface after cursor ``since`` (default: since the
        previous receive); waits up to ``timeout_s`` for something to arrive."""
        rt = self._runtime(name)
        protocol = self._stream_protocol(rt, iface)
        text, start, end = protocol.raw_read(rt.raw_end.get(iface) if since is None else since, timeout_s)
        rt.raw_end[iface] = end
        return Result.success(f"{name}: {len(text)} character(s) on {iface}", {"text": text, "start": start, "end": end})

    def _stream_protocol(self, rt: TargetRuntime, iface: str) -> Any:
        protocol = self._interface(rt, iface).protocol
        if not hasattr(protocol, "raw_send"):
            raise NotSupported(f"interface '{iface}' has no raw stream access")
        return protocol

    @_target_op
    def http_request(self, name: str, iface: str, method: str, path: str, body: Any = None) -> Result:
        """Raw request on a request/response interface, for exploring undocumented behaviour."""
        rt = self._runtime(name)
        protocol = self._interface(rt, iface).protocol
        if not hasattr(protocol, "request"):
            raise NotSupported(f"interface '{iface}' does not take raw HTTP requests")
        answer = protocol.request(method, path, body)
        return Result.success(f"{name}: {method.upper()} {path} via {iface}: HTTP {answer['status']}", answer)

    def _operation(self, t: Target, op: str) -> Operation:
        ops = t.api.operations if t.api else {}
        if op not in ops:
            raise InvalidArgument(f"{t.name} has no device operation '{op}'", available=sorted(ops))
        return ops[op]

    def _interface(self, rt: TargetRuntime, iface: str) -> DeviceInterface:
        """Open (or reuse) a device interface: transport and protocol from the factory. On the
        console's port the console is the transport (decision 0014)."""
        t = rt.target
        spec = t.profile.interfaces.get(iface)
        if spec is None:
            raise NotSupported(f"{t.name} has no interface '{iface}'", available=sorted(t.profile.interfaces))

        def create() -> DeviceInterface:
            config = _capability_config(t, spec)
            resource = t.resource(spec.resource)[1] if spec.resource else None
            rtype = resource.type if resource else None
            transport = self.factory.create("transports", driver=spec.transport, config=config, resource_type=rtype)
            protocol = self.factory.create("protocols", driver=spec.protocol, config=config)
            if getattr(protocol, "REQUIRES_TRANSPORT", transport.KIND) != transport.KIND:
                raise ConfigError(f"protocol '{spec.protocol}' cannot run on transport '{spec.transport}'")
            if transport.KIND == "stream" and _on_console_port(t, spec):
                if problem := _baud_conflict(t, spec):
                    raise ConfigError(f"{t.name}: interface '{iface}': {problem}")
                console = self._capability(rt, "console")
                if isinstance(console, StreamConsole):
                    transport = ConsoleTransport(console)
            transport.open()
            try:
                protocol.bind(transport)
                events = {
                    o.name: o.bindings[iface]
                    for o in (t.api.operations.values() if t.api else [])
                    if o.kind is OperationKind.EVENT and iface in o.bindings
                }
                if events:
                    protocol.watch(events)
            except BaseException:
                transport.close()
                raise
            return DeviceInterface(iface, transport, protocol)

        if spec.resource:
            self._power_on_demand(rt, spec.resource)
        return rt.sessions.get_or_create(("interface", iface), create)

    # -- tests -------------------------------------------------------------------------
    @_target_op
    def test_run(
        self,
        name: str,
        suite: str | None = None,
        filter: str | None = None,
        image: str | None = None,
        baseline: str | None = None,
        *,
        progress: Progress | None = None,
    ) -> Result:
        """Run one of the target's bench suites (``tests`` in the target profile) with pytest
        and the EmbeddedRig plugin, and report each test's outcome. ``filter``: a pytest ``-k``
        expression. ``image``, ``baseline``: the images under test, as for ``device_update``.
        The suite runs in its own process, which takes the target's lease: this Lab releases
        it first and refuses other operations on the target until the run ends."""
        t = self.targets.get(name)
        suites = t.profile.tests
        if not suites:
            raise NotSupported(f"{name} has no test suites", hint="add tests: {<suite>: {path: ...}} to the target profile")
        if suite is None and len(suites) == 1:
            suite = next(iter(suites))
        spec = suites.get(suite or "")
        if spec is None:
            raise InvalidArgument(f"{name}: which suite? '{suite}' is not one of them", available=sorted(suites))
        path = Path(spec.path).expanduser()
        path = path if path.is_absolute() else self.profiles.origins[f"targets/{name}"] / path
        if not path.exists():
            raise ConfigError(f"{name}: test suite '{suite}' not found at {path}")
        images = {}
        if image is not None or baseline is not None:
            rt = self._runtime(name)
            images = {k: str(self._resolve_image(rt, v, "update")) for k, v in (("image", image), ("baseline", baseline)) if v}
        args = ["--embeddedrig-target", name, "--embeddedrig-profiles", self._profiles_path()]
        for key, value in images.items():
            args += [f"--embeddedrig-{key}", value]
        if filter:
            args += ["-k", filter]
        env = {**os.environ, **(self._env or {}), "EMBEDDEDRIG_STATE_DIR": str(self.state_dir)}
        run_dir = self.state_dir / "test-runs" / f"{name}-{suite}-{time.strftime('%Y%m%d-%H%M%S')}-{time.time_ns() % 10**6}"
        with self._lock:
            rt_open = self._runtimes.pop(name, None)
            self._testing[name] = str(suite)
        try:
            if rt_open is not None:
                rt_open.close()
            with heartbeat(progress, f"{name}: running the suite '{suite}'", interval=self.progress_interval):
                run = run_suite(path, run_dir, args + spec.args, env, spec.timeout)
        finally:
            with self._lock:
                self._testing.pop(name, None)
        counts = run.counts
        bad = [x["name"] for x in run.tests if x["outcome"] in ("failed", "error")]
        summary = f"{name}: {suite}: " + ", ".join(f"{n} {o}" for o, n in counts.items() if n or o == "passed")
        summary += f" in {run.duration_s:.1f} s" + (f"; failed: {', '.join(bad[:5])}" if bad else "")
        data = {"suite": suite, "path": str(path), "images": images, **counts, "duration_s": run.duration_s,
                "exit_code": run.exit_code, "tests": run.tests}
        warnings = [] if run.tests else ["no test was collected (check filter and images)"]
        artifacts = [_file_artifact("junit", run.junit), _file_artifact("output", run.output)]
        return Result.success(summary, data, artifacts=artifacts, warnings=warnings)

    # -- debugging (core.debug) --------------------------------------------------------
    @_target_op
    def debug_attach(self, name: str, core: str | None = None) -> Result:
        """Attach the debugger (the ``debug`` capability) to the core's GDB server from the
        profile's ``gdb`` block (``core`` names one of several) and halt the core. The session
        stays until ``debug_detach`` or the end of the lease; while it is attached, flash, reset
        and power are refused. Returns the core's status, as ``debug_status``."""
        rt = self._runtime(name)
        core = debug.core_name(rt.target, core)
        debug.check_managed(rt, "debug_attach")
        attached = rt.sessions.get(debug.key(core))
        verb = "already attached to"
        if attached is None:
            self._power_on_demand(rt, debug.cores(rt.target)[core].resource)
            server, warnings = self._gdb_server(rt.target, core)
            debugger = self._capability(rt, "debug")
            allowed = list(rt.target.profile.safety.get("allow") or [])
            workdir = self.state_dir / "debug" / name / (core or "core")
            session = debugger.attach(server, workdir, allowed=allowed)
            attached = rt.sessions.get_or_create(debug.key(core), lambda: debug.Attached(session, server, warnings))
            rt.state = None
            verb = "attached to"
        summary, data = debug.status_data(attached, attached.session.status())
        return Result.success(
            f"{name}: {verb} {attached.label} at {attached.server.address}, {summary}", data,
            warnings=attached.warnings,
        )

    @_target_op
    def debug_detach(self, name: str, core: str | None = None) -> Result:
        """End the debug session on the core: the debugger removes what it set and the core
        runs on."""
        rt = self._runtime(name)
        k = debug.key(debug.core_name(rt.target, core))
        if k not in rt.sessions:
            return Result.success(f"{name}: no debug session to detach", {"detached": False})
        label = rt.sessions.get(k).label
        errors = rt.sessions.close_where(lambda key: key == k)
        if errors:
            raise ToolFailed(f"{name}: detached from {label}, but {errors[0]}", hint="check that the core runs")
        return Result.success(f"{name}: detached from {label}, the core runs", {"detached": True})

    @_target_op
    def debug_status(self, name: str, core: str | None = None) -> Result:
        """Whether the core is halted or running; halted: PC, SP and LR, the PC and LR's
        caller symbolized with the core's ELF, and why it halted."""
        rt = self._runtime(name)
        attached = debug.session(rt, debug.core_name(rt.target, core))
        summary, data = debug.status_data(attached, attached.session.status())
        return Result.success(f"{name}: {summary}", data, warnings=attached.warnings)

    @_target_op
    def debug_halt(self, name: str, core: str | None = None) -> Result:
        """Halt the core; its status, as ``debug_status``."""
        rt = self._runtime(name)
        attached = debug.session(rt, debug.core_name(rt.target, core))
        attached.session.halt()
        rt.state = None
        summary, data = debug.status_data(attached, attached.session.status())
        return Result.success(f"{name}: {summary}", data, warnings=attached.warnings)

    @_target_op
    def debug_resume(self, name: str, core: str | None = None) -> Result:
        """Let the core run on."""
        rt = self._runtime(name)
        attached = debug.session(rt, debug.core_name(rt.target, core))
        attached.session.resume()
        return Result.success(f"{name}: {attached.label} runs", {"core": attached.server.core, "state": "running"})

    @_target_op
    def debug_step(self, name: str, core: str | None = None) -> Result:
        """Execute one instruction on the halted core; its status, as ``debug_status``."""
        rt = self._runtime(name)
        attached = debug.session(rt, debug.core_name(rt.target, core))
        attached.session.step()
        rt.state = None
        summary, data = debug.status_data(attached, attached.session.status())
        return Result.success(f"{name}: stepped, {summary}", data, warnings=attached.warnings)

    @_target_op
    def debug_breakpoint(
        self, name: str, at: str | int | None = None, action: str = "set", core: str | None = None
    ) -> Result:
        """The debug session's breakpoints, hardware breakpoints (a core has a few: 4 to 8 on a
        Cortex-M). ``set`` one at ``at``: an address (``0x...``) or a symbol of the core's ELF,
        ``FILE:SYMBOL`` for a static function several files have, ``SYMBOL+OFFSET``; ``clear``
        the one at ``at``, or all of them without it; ``list`` them. Setting and clearing need
        the core halted. Then ``debug_resume`` and ``debug_wait`` for the hit; detaching clears
        them."""
        if action not in debug.BREAKPOINT_ACTIONS:
            raise InvalidArgument(f"unknown breakpoint action '{action}'", available=list(debug.BREAKPOINT_ACTIONS))
        rt = self._runtime(name)
        attached = debug.session(rt, debug.core_name(rt.target, core))
        data: dict[str, Any] = {"core": attached.server.core, "action": action}
        if action == "set":
            if at is None:
                raise InvalidArgument("set a breakpoint where? give 'at': an address or a symbol")
            address, located = debug.resolve(attached, at)
            if address not in attached.breakpoints:
                attached.session.set_breakpoint(address)
                attached.breakpoints[address] = located
            rt.state = None  # the core may halt at any time now
            data.update(address=debug.word(address), location=located)
            summary = f"breakpoint at {debug.placed(address, located)}"
        elif action == "clear" and at is not None:
            address, located = debug.resolve(attached, at)
            attached.session.clear_breakpoint(address)
            attached.breakpoints.pop(address, None)
            data.update(address=debug.word(address), location=located)
            summary = f"cleared the breakpoint at {debug.placed(address, located)}"
        elif action == "clear":
            cleared = list(attached.breakpoints)
            for address in cleared:
                attached.session.clear_breakpoint(address)
                del attached.breakpoints[address]
            summary = f"cleared {len(cleared)} breakpoint(s)"
        else:
            shown = ", ".join(debug.placed(k, v) for k, v in sorted(attached.breakpoints.items()))
            summary = f"{len(attached.breakpoints)} breakpoint(s)" + (f": {shown}" if shown else "")
        data["breakpoints"] = debug.breakpoint_list(attached)
        return Result.success(f"{name}: {summary}", data, warnings=attached.warnings)

    @_target_op
    def debug_wait(self, name: str, timeout_s: float = 10.0, core: str | None = None) -> Result:
        """Wait until the core halts (at a breakpoint, in a fault handler that halts it), at most
        ``timeout_s`` seconds; its status, as ``debug_status``. Fails with ``timeout`` while it
        still runs."""
        if not 0 < timeout_s <= debug.MAX_WAIT:
            raise InvalidArgument(f"timeout_s must be more than 0 and at most {debug.MAX_WAIT:g} s")
        rt = self._runtime(name)
        attached = debug.session(rt, debug.core_name(rt.target, core))
        status = debug.wait_halted(attached, timeout_s, name)
        rt.state = None
        summary, data = debug.status_data(attached, status)
        return Result.success(f"{name}: {summary}", data, warnings=attached.warnings)

    @_target_op
    def debug_registers(self, name: str, core: str | None = None) -> Result:
        """The core's registers that the debugger reads (at least PC, SP and LR); the core must
        be halted."""
        rt = self._runtime(name)
        attached = debug.session(rt, debug.core_name(rt.target, core))
        registers = {k: debug.word(v) for k, v in attached.session.registers().items()}
        shown = ", ".join(f"{k} {v}" for k, v in registers.items())
        return Result.success(f"{name}: {shown}", {"core": attached.server.core, "registers": registers})

    @_target_op
    def debug_read_memory(self, name: str, address: str | int, size: int, core: str | None = None) -> Result:
        """Read ``size`` bytes (at most 4096) at ``address`` (hex) through the debugger: as hex,
        as text (``.`` for what isn't printable ASCII), and what symbol of the core's ELF the
        address is in. Most GDB servers read memory only while the core is halted."""
        if not 1 <= size <= debug.MAX_READ:
            raise InvalidArgument(f"size must be between 1 and {debug.MAX_READ}")
        start = parse_address(address)
        rt = self._runtime(name)
        attached = debug.session(rt, debug.core_name(rt.target, core))
        data = attached.session.read_memory(start, size)
        text = "".join(chr(b) if 32 <= b < 127 else "." for b in data)
        out: dict[str, Any] = {"core": attached.server.core, "address": debug.word(start), "size": size,
                               "hex": data.hex(), "text": text}
        located = attached.locate(start)
        if located is not None:
            out["location"] = located
        at = f" in {where(located)}" if where(located) else ""
        head = data[:16].hex(" ") + (" ..." if size > 16 else "")
        return Result.success(f"{name}: {size} byte(s) at {out['address']}{at}: {head}", out, warnings=attached.warnings)

    @_target_op
    def debug_fault(self, name: str, core: str | None = None) -> Result:
        """What the core shows about a fault, decoded as ``fault_decode`` decodes a log: the
        fault status registers in words, the faulting PC and its caller from the exception
        frame (the debugger's unwind, with the core's ELF), symbolized. Halt the core in the
        fault (e.g. in the fault handler) first."""
        rt = self._runtime(name)
        attached = debug.session(rt, debug.core_name(rt.target, core))
        summary, data, warnings = debug.fault_data(attached, attached.session.fault())
        return Result.success(f"{name}: {summary}", data, warnings=warnings + attached.warnings)

    @_target_op
    def debug_call(
        self, name: str, tool: str, args: dict[str, Any] | None = None, core: str | None = None, confirm: bool = False
    ) -> Result:
        """Run one of the debugger's own tools (``tool``, with its ``args``) in the attached
        session, for what the other debug operations don't cover; its answer as ``text``, and
        ``parsed`` where the backend reads it. The session owns the connection, so the
        debugger's tools for that are refused. Tools that write memory or flash need the target
        profile's ``safety.allow`` (e.g. ``debug.write_memory``) and ``confirm``."""
        rt = self._runtime(name)
        attached = debug.session(rt, debug.core_name(rt.target, core))
        need = attached.session.tool_safety(tool)
        if need is not None:
            _check_dangerous(rt.target, need, f"the debugger's {tool}", confirm)
        rt.state = None
        out = attached.session.call(tool, dict(args or {}))
        first = next((line.strip() for line in out.text.splitlines() if line.strip()), "")
        data = {"core": attached.server.core, "tool": tool, "text": out.text, "parsed": out.parsed}
        return Result.success(f"{name}: {tool}: {first}", data)

    @_target_op
    def debug_mode(self, name: str, mode: str) -> Result:
        """Switch the target's debug access. ``managed`` (the default): the debug operations
        here. ``direct``: for a debugger outside EmbeddedRig, such as an IDE's GDB; the debug
        sessions here detach, the core's GDB servers are free, and this session keeps the lease
        (without the idle timeout) while flash, reset, power and the debug operations are
        refused, until ``debug_mode managed`` or the end of the lease."""
        if mode not in debug.MODES:
            raise InvalidArgument(f"unknown debug mode '{mode}'", available=list(debug.MODES))
        rt = self._runtime(name)
        servers = debug.cores(rt.target)
        if not servers:
            raise NotSupported(f"{name} has no GDB server", hint="add a gdb block to the target profile")
        warnings: list[str] = []
        if mode == "direct":
            warnings += [f"detach: {e}" for e in rt.sessions.close_where(debug.is_session)]
            for spec in servers.values():
                self._power_on_demand(rt, spec.resource)
        before, rt.debug_mode = rt.debug_mode, mode
        rt.lease.annotate(debug_mode=mode)
        gdb = {core or "-": self._describe_gdb(rt.target, spec)["address"] for core, spec in servers.items()}
        data = {"mode": mode, "previous": before, "gdb": gdb, "lease": rt.info()}
        if mode == "direct":
            summary = f"{name}: direct debug mode, the GDB server(s) {', '.join(str(a) for a in gdb.values())} are free; this session keeps the lease"
        else:
            summary = f"{name}: managed debug mode"
        return Result.success(summary, data, warnings=warnings)

    def _gdb_server(self, t: Target, core: str | None) -> tuple[GdbServer, list[str]]:
        """Where the core's debug session connects, from the profile's ``gdb`` block."""
        described = self._describe_gdb(t, debug.cores(t)[core])
        if described.get("problem"):
            raise ConfigError(f"{t.name}: gdb{f' {core!r}' if core else ''}: {described['problem']}")
        warnings = []
        elf = Path(described["elf"]) if described["elf_exists"] else None
        if described["elf"] and elf is None:
            warnings.append(f"no symbols: the ELF {described['elf']} does not exist (yet)")
        return GdbServer(described["address"], core, elf), warnings

    def _debug_info(self, t: Target) -> dict[str, Any] | None:
        """The debug mode and, held here, the attached sessions."""
        if not debug.cores(t) and "debug" not in t.profile.capabilities:
            return None
        rt = self._runtimes.get(t.name)
        if rt is not None and rt.lease.active:
            return {"mode": rt.debug_mode, "attached": [a.server.core or "-" for a in debug.attached(rt)]}
        other = self.leases.holder(f"target:{t.name}") or {}
        return {"mode": other.get("debug_mode", "managed"), "attached": None}

    # -- lifecycle ---------------------------------------------------------------------
    @_target_op
    def acquire(self, name: str) -> Result:
        """Lease a target and its bench resources until ``release`` (or the idle timeout)."""
        held = name in self._runtimes
        rt = self._runtime(name)
        verb = "already held" if held else "acquired"
        return Result.success(f"{name}: lease {verb} by {self.holder}", rt.info())

    @_target_op
    def hold(self, name: str, command: list[str]) -> Result:
        """Keep the target's lease while ``command`` runs, then release it (if it wasn't held
        before): for a tool that reaches the target outside EmbeddedRig, such as a debugger on
        the GDB port. The command shares this process's stdin, stdout and stderr, so an MCP
        server over stdio works through it. No port or probe is opened, but what the bench powers
        on demand is switched on, as the command may use any of it."""
        if not command:
            raise InvalidArgument("hold needs a command to run")
        self.targets.get(name)
        held = name in self._runtimes
        rt = self._runtime(name)
        try:
            for resource in used_resources(rt.target):
                self._power_on_demand(rt, resource)
            code = run_attached(command)
        finally:
            if not held:
                with self._lock:
                    rt = self._runtimes.pop(name, None)
                if rt is not None:
                    rt.close()
        return Result.success(
            f"{name}: held while {command[0]} ran (exit code {code})", {"command": command, "exit_code": code}
        )

    @_target_op
    def release(self, name: str) -> Result:
        """Close the target's sessions (ports, probes) and release its lease."""
        self.targets.get(name)
        with self._lock:
            rt = self._runtimes.pop(name, None)
        if rt is None:
            return Result.success(f"{name}: no lease held here", {"released": False})
        errors = rt.close()
        return Result.success(
            f"{name}: lease released", {"released": True}, warnings=[f"close: {e}" for e in errors]
        )

    def close(self) -> None:
        """Release every lease and session held by this Lab."""
        self._closed.set()
        with self._lock:
            for name in list(self._runtimes):
                self._runtimes.pop(name).close()

    def _runtime(self, name: str) -> TargetRuntime:
        """The target's runtime; takes the lease on first use and keeps it."""
        with self._lock:
            if name in self._testing:
                raise TargetBusy(
                    f"{name}: test_run is running the suite '{self._testing[name]}' on it",
                    hint="retry once test_run has returned",
                )
            rt = self._runtimes.get(name)
            if rt is None or not rt.lease.active:
                rt = TargetRuntime(self.targets.get(name), self.leases, self.holder)
                self._runtimes[name] = rt
                self._start_reaper()
            return rt

    @contextmanager
    def _activity(self, name: str) -> Iterator[None]:
        with self._lock:
            self._busy[name] = self._busy.get(name, 0) + 1
        try:
            yield
        finally:
            with self._lock:
                self._busy[name] -= 1
                self._last_used[name] = time.monotonic()
                if name in self._runtimes:
                    self._runtimes[name].used_on_demand(self._last_used[name])

    def _start_reaper(self) -> None:
        with self._lock:
            powered = any(rt.on_demand for rt in self._runtimes.values())
            if self._reaper is not None or (self.lease_idle_s is None and not powered):
                return
            self._reaper = threading.Thread(target=self._reap, daemon=True, name="lease-reaper")
            self._reaper.start()

    def _reap_interval(self) -> float:
        waits = [self.lease_idle_s] if self.lease_idle_s is not None else []
        waits += [e.idle_off for rt in self._runtimes.values() for e in rt.on_demand.values() if e.idle_off]
        return max(0.05, min([1.0] + [w / 4 for w in waits]))

    def _reap(self) -> None:
        """Switch off what was powered on demand and not used for its ``idle_off``, and release
        leases of targets that had no operation for ``lease_idle_s``; not of one in direct debug
        mode, which another debugger uses without operations here."""
        while not self._closed.wait(self._reap_interval()):
            now = time.monotonic()
            with self._lock:
                for name in list(self._runtimes):
                    rt = self._runtimes[name]
                    if self._busy.get(name, 0):
                        continue
                    for outlet in rt.idle_on_demand(now) if rt.debug_mode == "managed" else ():
                        rt.power_off(outlet)
                    idle = now - self._last_used.get(name, now)
                    if rt.debug_mode == "direct" or self.lease_idle_s is None:
                        continue  # another debugger works on it, outside EmbeddedRig
                    if idle >= self.lease_idle_s:
                        self._runtimes.pop(name).close()

    def _lease_info(self, name: str) -> dict[str, Any] | None:
        if name in self._runtimes:
            last = self._last_used.get(name)
            idle = round(time.monotonic() - last, 1) if last is not None and not self._busy.get(name) else 0.0
            return {**self._runtimes[name].info(), "idle_release_s": self.lease_idle_s, "idle_s": idle}
        other = self.leases.holder(f"target:{name}")
        return {**other, "held_here": False} if other is not None else None

    # -- helpers -----------------------------------------------------------------------
    def _record(self, op: str, target: str, args: dict[str, Any], result: Result, duration: float) -> None:
        entry = {
            "op": op,
            "target": target,
            "args": args,
            "ok": result.ok,
            "summary": result.summary,
            "error": (result.error or {}).get("code"),
            "duration_s": round(duration, 3),
            "artifacts": [a.uri for a in result.artifacts],
            "warnings": len(result.warnings),
        }
        try:
            self.journal.append(entry)
        except OSError as exc:
            result.warnings.append(f"not journaled: {exc}")

    def _describe_capability(self, t: Target, kind: str) -> dict[str, Any]:
        spec = t.profile.capabilities[kind]
        out: dict[str, Any] = {}
        if kind not in CAPABILITY_INTERFACES and kind not in _CAPABILITY_GROUPS:
            out["problem"] = f"unknown capability kind '{kind}'"
        if spec.via:
            other = t.profile.capabilities.get(spec.via)
            if other is None or other.via:
                return {**out, "via": spec.via, "selected": None, "problem": f"invalid via '{spec.via}'"}
            base = self._select_capability(t, spec.via)
            impl = base.implementation
            out.update(via=spec.via, **base.describe())
            if impl is None and (off := self._off_outlet(t, other.resource)):
                out["off"] = off
            if impl is not None and kind not in impl.provides:
                out["selected"] = None
                out["problem"] = f"'{impl.name}' (used for {spec.via}) does not provide '{kind}'"
            return out
        sel = self._select_capability(t, kind)
        out.update(sel.describe())
        if spec.resource:
            out["resource"] = t.profile.resource_name(spec.resource)
        if spec.runs_on:
            out["runs_on"] = t.profile.resource_name(spec.runs_on)
        if spec.slots:
            out["slots"] = {n: {"base_address": hex(s.base_address), "image": s.image} for n, s in spec.slots.items()}
        if not sel.ok:
            if "problem" not in out and (off := self._off_outlet(t, spec.resource)):
                out["off"] = off
            else:
                out.setdefault("problem", "no implementation available")
        return out

    def _off_outlet(self, t: Target, ref: str | None) -> str | None:
        """Why a resource powered on demand isn't there: its outlet is off until it is used."""
        res = t.resource(ref)[1] if ref else None
        off = off_outlet(res, t.bench.resources, self.registry, self.ctx) if res is not None and t.bench else None
        return f"its outlet {off} is off; it is switched on when used" if off else None

    def _select_capability(self, t: Target, kind: str) -> Selection:
        """The profile's driver or ``prefer`` list; without them the backend its bench
        resource names (e.g. an outlet's switch), else every candidate."""
        spec = t.profile.capabilities[kind]
        group = _CAPABILITY_GROUPS.get(kind, "backends")
        resource = t.resource(spec.resource)[1] if spec.resource else None
        config = _capability_config(t, spec)
        driver = spec.driver
        by_resource = driver in (None, "auto") and not spec.prefer and resource is not None and bool(resource.backend)
        if by_resource:
            driver = resource.backend
        sel = self.factory.select(
            group,
            kind=kind if group == "backends" else None,
            driver=driver,
            prefer=spec.prefer,
            config=config,
            resource_type=resource.type if resource else None,
        )
        return replace(sel, source="resource") if by_resource else sel

    def _describe_gdb(self, t: Target, spec: GdbSpec) -> dict[str, Any]:
        """The GDB server's address and the ELF, for an external debugger (no lease needed)."""
        name, resource = t.resource(spec.resource)
        host = resource.model_dump().get("host") if resource else None
        out: dict[str, Any] = {
            "resource": name,
            "address": f"{host}:{spec.port}" if host else None,
            "elf": None,
            "elf_exists": False,
        }
        if resource is None:
            out["problem"] = f"no bench resource '{name}'"
        elif not host:
            out["problem"] = f"bench resource '{name}' has no host"
        if spec.elf:
            path = self._artifact_path(t, spec.elf) or Path(spec.elf).expanduser()
            out["elf"], out["elf_exists"] = str(path), path.is_file()
        return out

    def _artifact_path(self, t: Target, key: str) -> Path | None:
        """Where artifact ``key`` is: from this process's last build, else as the build
        capability declares it (``artifacts`` under ``cwd``)."""
        rt = self._runtimes.get(t.name)
        if rt is not None and key in rt.artifacts:
            return rt.artifacts[key]
        build = t.profile.capabilities.get("build")
        declared = (build.params.get("artifacts") or {}) if build else {}
        if key not in declared:
            return None
        return Path(str(build.params.get("cwd") or ".")).expanduser().resolve() / str(declared[key])

    # -- ELF tools: read an ELF, need no target (no lease, not journaled) ----------------
    @_guarded
    def elf_symbolize(
        self, addresses: list[str | int], target: str | None = None, core: str | None = None, elf: str | None = None
    ) -> Result:
        """For each address (hex): the function or object and the offset into it, the source
        file and line, and the functions inlined there. The ELF: ``elf`` (a path, or an
        artifact name of ``target``), else ``target``'s (see ``_elf_path``)."""
        if not addresses:
            raise InvalidArgument("give at least one address")
        path = self._elf_path(target, core, elf)
        image = open_elf(path)
        found = [image.symbolize(parse_address(a)) for a in addresses]
        shown = "; ".join(f"{r['address']} {where(r) or '?'}" for r in found[:5])
        more = f" (+{len(found) - 5} more)" if len(found) > 5 else ""
        unknown = sum(1 for r in found if r["symbol"] is None)
        warnings = [f"{unknown} address(es) are in no symbol of {path.name}"] if unknown else []
        warnings += _dwarf_warnings(image)
        data = {"elf": str(path), "addresses": found}
        return Result.success(f"{path.name}: {shown}{more}", data, warnings=warnings)

    @_guarded
    def elf_size_report(
        self,
        target: str | None = None,
        core: str | None = None,
        elf: str | None = None,
        top: int = 20,
        filter: str | None = None,
        memory: str | None = None,
    ) -> Result:
        """Flash and RAM use of an ELF: per memory region (the target's board map, else
        Cortex-M's address map), GNU size's text/data/bss, the sections, and the ``top``
        largest functions and objects (``filter``: regex on the name; ``memory``: a region)."""
        path = self._elf_path(target, core, elf)
        t = self.targets.get(target) if target else None
        regions = memory_map(t.board.memory) if t is not None and t.board is not None else {}
        report = open_elf(path).size_report(regions or None, top, filter, memory)
        parts = []
        for name, r in report["regions"].items():
            share = f" ({r['percent']} % of {r['size']})" if r.get("percent") is not None else ""
            parts.append(f"{name} {r['used']} B{share}")
        summary = f"{path.name}: " + ", ".join(parts)
        if filter or memory:
            summary += f"; {report['symbols_matched']} symbol(s) match, {report['symbols_matched_size']} B"
        warnings = []
        if report["outside_regions"]:
            warnings.append(f"{report['outside_regions']} byte(s) lie outside the memory regions")
        if not regions:
            warnings.append("regions follow Cortex-M's address map (flash below 0x20000000); "
                            "a target whose board has a memory map gives exact regions and sizes")
        return Result.success(summary, {"elf": str(path), **report}, warnings=warnings)

    @_guarded
    def fault_decode(
        self, text: str, target: str | None = None, core: str | None = None, elf: str | None = None
    ) -> Result:
        """Decode a Cortex-M fault dump from a log (Zephyr's, or register lines such as
        ``CFSR: 0x...``): the fault status bits in words, the faulting address, and PC and LR
        symbolized when an ELF is known (as for ``elf_symbolize``; without one, no symbols)."""
        path = self._elf_path(target, core, elf) if (target or elf) else None
        image = open_elf(path) if path is not None else None
        summary, data, warnings = decode_fault(text, image.symbolize if image else None)
        warnings += _dwarf_warnings(image) if image else []
        return Result.success(summary, {"elf": str(path) if path else None, **data}, warnings=warnings)

    def _elf_path(self, target: str | None, core: str | None, elf: str | None) -> Path:
        """``elf`` (an artifact name of ``target``, or a path), else the target's ELF: from its
        profile's ``gdb`` block (``core`` names one of several), else its build's ``elf``
        artifact (the last build's, or as declared)."""
        t = self.targets.get(target) if target else None
        if elf is not None:
            path = (self._artifact_path(t, elf) if t is not None else None) or Path(elf).expanduser()
        elif t is None:
            raise InvalidArgument("which ELF? give elf (a path) or a target")
        else:
            path = self._target_elf(t, core)
        if not path.is_file():
            raise InvalidArgument(f"ELF not found: {path}", hint="build the target first, or pass elf")
        return path

    def _target_elf(self, t: Target, core: str | None) -> Path:
        gdb = t.profile.gdb
        if isinstance(gdb, dict) and gdb:
            if core is None and len(gdb) > 1:
                raise InvalidArgument(f"{t.name} has several cores: name one", available=sorted(gdb))
            name = core if core is not None else next(iter(gdb))
            if name not in gdb:
                raise InvalidArgument(f"{t.name} has no core '{name}'", available=sorted(gdb))
            if not gdb[name].elf:
                raise InvalidArgument(f"{t.name}: core '{name}' names no ELF", hint="add elf to its gdb entry, or pass elf")
            key = gdb[name].elf
        else:
            if core is not None:
                raise InvalidArgument(f"{t.name} names no cores (gdb block per core)")
            key = gdb.elf if isinstance(gdb, GdbSpec) else None
        if key:
            return self._artifact_path(t, key) or Path(key).expanduser()
        path = self._artifact_path(t, "elf")
        if path is None:
            raise InvalidArgument(
                f"{t.name}: no ELF known", hint="add elf to the profile's gdb block or an 'elf' build artifact, or pass elf"
            )
        return path

    def _describe_interface(self, t: Target, name: str) -> dict[str, Any]:
        spec = t.profile.interfaces[name]
        resource = t.resource(spec.resource)[1] if spec.resource else None
        config = {**spec.params, "resource": resource.model_dump() if resource else None}
        tr = self.factory.select(
            "transports", driver=spec.transport, config=config, resource_type=resource.type if resource else None
        )
        pr = self.factory.select("protocols", driver=spec.protocol, config=config)
        out: dict[str, Any] = {
            "transport": tr.describe(),
            "protocol": pr.describe(),
            "resource": t.profile.resource_name(spec.resource) if spec.resource else None,
        }
        problems = []
        if not tr.ok:
            problems.append(f"transport '{spec.transport}' unavailable")
        if not pr.ok:
            problems.append(f"protocol '{spec.protocol}' unavailable")
        if tr.ok and pr.ok:
            kind = getattr(tr.implementation.cls, "KIND", None)
            needs = getattr(pr.implementation.cls, "REQUIRES_TRANSPORT", None)
            if needs and kind != needs:
                problems.append(f"protocol '{spec.protocol}' needs a {needs} transport, '{spec.transport}' is {kind}")
            if kind == "stream" and _on_console_port(t, spec):
                out["shares_port_with"] = "console"
                if conflict := _baud_conflict(t, spec):
                    problems.append(conflict)
        if not (tr.ok and pr.ok) and (off := self._off_outlet(t, spec.resource)):
            problems.clear()
            out["off"] = off
        out["usable"] = not problems
        if problems:
            out["problem"] = "; ".join(problems)
        return out


class _UpdateDevice(DeviceAccess):
    """The device as an updater sees it: bindings on one interface, and API operations
    (on that interface where they are bound to it)."""

    def __init__(self, lab: Lab, rt: TargetRuntime, iface: str) -> None:
        self.lab, self.rt, self.iface = lab, rt, iface

    def call(
        self,
        binding: dict[str, Any],
        args: dict[str, Any],
        timeout: float | None = None,
        *,
        progress: TransferProgress | None = None,
    ) -> Any:
        return self.lab._interface(self.rt, self.iface).protocol.call(binding, args, timeout, progress=progress)

    def operation(self, op: str, args: dict[str, Any] | None = None) -> Any:
        bound = self.iface in self.lab._operation(self.rt.target, op).bindings
        return self.lab._call_operation(self.rt, op, args, self.iface if bound else None)[1]


def _file_artifact(name: str, path: Path) -> Artifact:
    return Artifact(name=name, uri=path.resolve().as_uri(), size=path.stat().st_size if path.exists() else None)


def _dwarf_warnings(image: Any) -> list[str]:
    if not image.has_dwarf:
        return [f"{image.path.name} has no DWARF debug info: functions from the symbol table, no source lines"]
    problem, image.dwarf_problem = image.dwarf_problem, None
    return [problem] if problem else []


def _check_signals(signals: list[str]) -> None:
    if not signals or len(set(signals)) != len(signals):
        raise InvalidArgument("give each signal once, and at least one")


def _capture_artifact(path: Path) -> Artifact:
    return _file_artifact("signals.csv", path).model_copy(update={"media_type": "text/csv"})


def _skipped(result: Result) -> bool:
    return bool(result.ok and isinstance(result.data, dict) and result.data.get("skipped"))


def _check_dangerous(t: Target, operation: str, what: str, confirm: bool) -> None:
    """A dangerous operation needs the target profile's ``safety.allow`` and an explicit
    confirmation (an argument, or a front end asking the user)."""
    if operation not in (t.profile.safety.get("allow") or []):
        raise SafetyRefused(
            f"{t.name}: {what} is not allowed by the target profile",
            operation=operation,
            hint=f"add '{operation}' to safety.allow in the target profile",
        )
    if not confirm:
        raise SafetyRefused(
            f"{t.name}: {what} needs a confirmation",
            operation=operation,
            needs_confirmation=True,
            hint="repeat it with confirm=true once the user agreed",
        )


def _journaled_signature(op: str) -> inspect.Signature | None:
    """The parameters of the journaled operation ``op`` (``None`` if there is none)."""
    fn = getattr(Lab, op, None)
    return inspect.signature(fn) if getattr(fn, "journaled", False) else None


def _on_console_port(t: Target, spec: InterfaceSpec) -> bool:
    """Whether the interface names the bench resource that the target's console is on."""
    caps = t.profile.capabilities
    console = caps.get("console")
    if console is not None and console.via:
        console = caps.get(console.via)
    if console is None or not console.resource or not spec.resource:
        return False
    return t.resource(console.resource)[0] == t.resource(spec.resource)[0]


def _baud_conflict(t: Target, spec: InterfaceSpec) -> str | None:
    """One port has one speed, the console's: a different one at the interface is a mistake."""
    console = t.profile.capabilities["console"].params.get("baud", 115200)
    baud = spec.params.get("baud", console)
    return None if int(baud) == int(console) else f"baud {baud}, but the console on the same port has {console}"


def _capability_config(t: Target, spec: CapabilitySpec | InterfaceSpec) -> dict[str, Any]:
    """What an implementation receives: its parameters, its bench resource and the board."""
    resource = t.resource(spec.resource)[1] if spec.resource else None
    config = {
        **spec.params,
        "resource": resource.model_dump() if resource else None,
        "board": t.board.model_dump(include={"mcu", "memory"}) if t.board else None,
    }
    if runs_on := getattr(spec, "runs_on", None):
        host = t.resource(runs_on)[1]
        config["tool_host"] = host.model_dump() if host else {"type": "missing"}
    return config
