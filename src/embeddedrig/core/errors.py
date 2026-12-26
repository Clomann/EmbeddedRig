"""Typed errors: TargetBusy, NoDriverAvailable, Timeout, ExpectMismatch, SafetyRefused, ...

Every error has a stable ``code`` and serializes to a dict, so front ends can report it
without knowing the concrete type.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any


class EmbeddedRigError(Exception):
    """Base class for all errors raised by embeddedrig."""

    code = "error"

    def __init__(self, message: str, **details: Any) -> None:
        super().__init__(message)
        self.details = details

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"code": self.code, "message": str(self)}
        if self.details:
            out["details"] = self.details
        return out


class ConfigError(EmbeddedRigError):
    """A profile is missing, malformed or references something that does not exist."""

    code = "config_error"


class UnknownTarget(EmbeddedRigError):
    code = "unknown_target"


class InvalidArgument(EmbeddedRigError):
    """A caller passed an argument that cannot be used (e.g. a malformed regex)."""

    code = "invalid_argument"


class NotSupported(EmbeddedRigError):
    """The target or implementation does not offer the requested operation."""

    code = "not_supported"


@dataclass(frozen=True)
class Rejection:
    """Why the factory did not choose a candidate implementation."""

    name: str
    reason: str

    def to_dict(self) -> dict[str, str]:
        return asdict(self)


class NoDriverAvailable(EmbeddedRigError):
    """No implementation could be selected; carries one reason per rejected candidate."""

    code = "no_driver_available"

    def __init__(self, what: str, rejections: list[Rejection]) -> None:
        reasons = "; ".join(f"{r.name}: {r.reason}" for r in rejections) or "no candidates"
        super().__init__(
            f"No implementation available for {what} ({reasons})",
            rejected=[r.to_dict() for r in rejections],
        )
        self.what = what
        self.rejections = rejections


class TargetBusy(EmbeddedRigError):
    code = "target_busy"


class ResourceUnavailable(EmbeddedRigError):
    code = "resource_unavailable"


class ConnectionLost(ResourceUnavailable):
    """The device took the connection, but it broke or timed out before the whole answer was in.
    ``sent``: the request went out completely, so the device may have acted on it."""

    def __init__(self, message: str, *, sent: bool, **details: Any) -> None:
        super().__init__(message, sent=sent, **details)
        self.sent = sent


class OperationTimeout(EmbeddedRigError):
    code = "timeout"


class BuildFailed(EmbeddedRigError):
    """The build command failed; ``details`` carries the log tail and the full log's path."""

    code = "build_failed"


class DeviceError(EmbeddedRigError):
    """The device answered an operation with an error (HTTP status, ``ERR`` line, no match)."""

    code = "device_error"


class UnreadableAnswer(DeviceError):
    """The device carried out the request, but its answer is not in the protocol's format."""


class UpdateFailed(EmbeddedRigError):
    """A software update did not complete; ``failed_phase`` says where."""

    code = "update_failed"


class ResultInvalid(EmbeddedRigError):
    """The device's answer does not match the operation's result schema."""

    code = "result_invalid"


class ToolFailed(EmbeddedRigError):
    """An external tool (probe-rs, OpenOCD, ...) failed; ``details`` carries command and output."""

    code = "tool_failed"


class ExpectMismatch(EmbeddedRigError):
    """An expected pattern did not appear; ``details`` carries the output tail."""

    code = "expect_mismatch"


class SafetyRefused(EmbeddedRigError):
    """A dangerous operation was refused by the profile's safety settings."""

    code = "safety_refused"
