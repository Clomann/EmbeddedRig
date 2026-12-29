"""Pydantic models for the profile files.

Where a driver or a transport is configured, unknown keys are kept as its parameters (``params``);
they are validated by the implementation the factory selects, not here. Elsewhere an unknown key
is a mistake (``mistakes``), which the loader reports.
"""

from __future__ import annotations

import difflib
from collections.abc import Iterable
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator


class _WithParams(BaseModel):
    model_config = ConfigDict(extra="allow")

    @property
    def params(self) -> dict[str, Any]:
        return dict(self.model_extra or {})


def unknown_key(key: str, known: Iterable[str], where: str = "is ignored") -> str:
    close = difflib.get_close_matches(key, list(known), n=1)
    return f"unknown key '{key}' {where}" + (f", did you mean '{close[0]}'?" if close else "")


class _Known(BaseModel):
    """All keys are EmbeddedRig's own, so any other is a mistake. It is reported and ignored, so that a
    typo in one place doesn't take the whole profile away."""

    model_config = ConfigDict(extra="allow")

    @property
    def mistakes(self) -> list[str]:
        return [unknown_key(key, type(self).model_fields) for key in self.model_extra or {}]


class OnDemandPower(BaseModel):
    """A resource the bench switches on only while it is used (decisions 0007 and 0015). ``switch``
    names the ``power_switch`` resource of its outlet, on the same bench, or several if it needs
    more than one (e.g. a board and the network adapter it is reached through); ``idle_off`` how long,
    in seconds, it stays on after it was last used (``None``: until the lease that switched it
    on ends); ``settle`` how long to wait after switching it on before it counts as present, for
    an instrument that comes up in stages (a Saleae shows up, loads its firmware and reconnects);
    ``timeout`` how long to wait after that until it is present."""

    model_config = ConfigDict(extra="forbid")

    switch: str | list[str] = Field(min_length=1)
    idle_off: float | None = Field(default=300.0, gt=0)
    settle: float = Field(default=0.0, ge=0)
    timeout: float = Field(default=30.0, gt=0)

    @property
    def switches(self) -> list[str]:
        """The outlets, in the order they are switched on."""
        return [self.switch] if isinstance(self.switch, str) else list(dict.fromkeys(self.switch))


class Resource(_WithParams):
    """A physical thing on the bench (probe, serial port, instrument, network endpoint);
    ``power`` if the bench switches it on only while it is used."""

    type: str
    backend: str | None = None
    power: OnDemandPower | None = None


class BenchProfile(_Known):
    bench: str
    description: str = ""
    resources: dict[str, Resource] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _check_outlets(self) -> BenchProfile:
        for name, res in self.resources.items():
            for switch in res.power.switches if res.power else ():
                outlet = self.resources.get(switch)
                if outlet is None or outlet.type != "power_switch":
                    raise ValueError(
                        f"resource '{name}': power.switch '{switch}' is not a power_switch resource of this bench"
                    )
                if outlet.power is not None:
                    raise ValueError(f"resource '{name}': its outlet '{switch}' can't be powered on demand itself")
        return self


class BoardProfile(_WithParams):
    board: str
    description: str = ""
    mcu: dict[str, Any] = Field(default_factory=dict)
    memory: dict[str, Any] = Field(default_factory=dict)


class FlashSlot(BaseModel):
    """One of several places in the flash that images go to (e.g. a core's): the address of a raw
    ``.bin`` image, and the image flashed there by default (an artifact name or a path)."""

    model_config = ConfigDict(extra="forbid")

    base_address: int
    image: str | None = None


class CapabilitySpec(_WithParams):
    """How a target gets one capability: a driver (or ``auto``), or ``via`` another capability.

    ``runs_on`` names the ``tool_host`` bench resource whose command line tools the driver uses, for
    drivers that run one (``command``, ``cli-tool``, ``probe-rs``, ``openocd``); default: this host.

    For ``power`` only: ``powers`` names the bench resources that lose power with the target
    (e.g. a probe and a USB-UART on the same cable), and ``powers_timeout`` how long, in
    seconds, to wait for them after the power comes back.

    For ``flash`` only: ``slots`` names the places images go to, for a target with more than one,
    such as one per core (``slots: {cm7: {base_address: 0x08000000, image: ...}, cm4: {...}}``)
    instead of a single ``base_address``."""

    driver: str | None = None
    prefer: list[str] = Field(default_factory=list)
    resource: str | None = None
    via: str | None = None
    runs_on: str | None = None
    powers: list[str] = Field(default_factory=list)
    powers_timeout: float = 20.0
    slots: dict[str, FlashSlot] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _via_is_exclusive(self) -> CapabilitySpec:
        if self.via and (self.driver or self.prefer):
            raise ValueError("'via' cannot be combined with 'driver' or 'prefer'")
        if self.via and self.runs_on:
            raise ValueError("'runs_on' belongs to the capability that 'via' names")
        return self


class InterfaceSpec(_WithParams):
    """A device interface: transport + protocol, e.g. http + rest-json."""

    transport: str
    protocol: str
    resource: str | None = None


class ActionSpec(_WithParams):
    description: str = ""
    args: dict[str, dict[str, Any]] = Field(default_factory=dict)
    steps: list[Any] = Field(default_factory=list)
    dangerous: bool = False


class TestSuiteSpec(_Known):
    """A pytest bench suite for ``test_run``: a directory or file (relative to the profiles
    root), extra pytest arguments, and how long a run may take."""

    path: str
    args: list[str] = Field(default_factory=list)
    timeout_s: float = 1800.0


class GdbSpec(_Known):
    """Where an external debugger finds the target: the GDB server on a bench resource's host
    (e.g. OpenOCD's or Renode's) and the ELF with the symbols, as a build artifact name or a
    path. EmbeddedRig only reports them (``target_describe``); ``embeddedrig hold`` keeps the lease
    while the debugger works. A target with several cores names one per core instead
    (``gdb: {cm7: {...}, cm4: {...}}``)."""

    resource: str
    port: int = 3333
    elf: str | None = None


class TargetProfile(_Known):
    target: str
    description: str = ""
    board: str
    bench: str
    api: str | None = None
    uses: dict[str, str] = Field(default_factory=dict)  # alias -> bench resource name
    capabilities: dict[str, CapabilitySpec] = Field(default_factory=dict)
    interfaces: dict[str, InterfaceSpec] = Field(default_factory=dict)
    default_interface: str | None = None
    wiring: dict[str, dict[str, str]] = Field(default_factory=dict)  # signal -> {la: "res.ch0", ...}
    states: dict[str, list[Any]] = Field(default_factory=dict)
    actions: dict[str, ActionSpec] = Field(default_factory=dict)
    safety: dict[str, Any] = Field(default_factory=dict)
    tests: dict[str, TestSuiteSpec] = Field(default_factory=dict)  # suite name -> spec
    gdb: GdbSpec | dict[str, GdbSpec] | None = None  # one server, or one per core

    @model_validator(mode="before")
    @classmethod
    def _split_default_interface(cls, data: Any) -> Any:
        """``interfaces: {default: rest}`` is written inline in YAML; store it separately."""
        if isinstance(data, dict) and isinstance(data.get("interfaces"), dict):
            interfaces = dict(data["interfaces"])
            default = interfaces.pop("default", None)
            if isinstance(default, str):
                data = {**data, "interfaces": interfaces, "default_interface": default}
        return data

    def resource_name(self, ref: str) -> str:
        """Resolve a resource reference through the ``uses`` aliases."""
        return self.uses.get(ref, ref)
