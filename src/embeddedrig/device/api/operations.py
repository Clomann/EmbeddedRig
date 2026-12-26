"""Operation model: command, read, event, update.

An operation is a named, typed action on the device. Its ``bindings`` say how it is carried
out on each device interface (e.g. ``rest``, ``test_api``); their content is interpreted by
the interface's protocol.
"""

from __future__ import annotations

from enum import Enum
from typing import Any

from pydantic import BaseModel, Field


class OperationKind(str, Enum):
    COMMAND = "command"
    READ = "read"
    EVENT = "event"
    UPDATE = "update"


class Operation(BaseModel):
    name: str
    kind: OperationKind
    description: str = ""
    args: dict[str, dict[str, Any]] = Field(default_factory=dict)  # JSON-schema properties
    optional: list[str] = Field(default_factory=list)  # args that may be missing ("{name?}" in bindings)
    result: dict[str, Any] | None = None  # JSON schema of the result
    bindings: dict[str, dict[str, Any]] = Field(default_factory=dict)

    def args_schema(self) -> dict[str, Any]:
        """JSON schema for the arguments; required are those without a ``default`` that aren't
        ``optional``."""
        return {
            "type": "object",
            "properties": self.args,
            "required": [k for k, v in self.args.items() if "default" not in v and k not in self.optional],
            "additionalProperties": False,
        }

    def describe(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "kind": self.kind.value,
            "description": self.description,
            "args": self.args_schema(),
            "result": self.result,
            "interfaces": sorted(self.bindings),
        }


class ApiSpec(BaseModel):
    name: str
    operations: dict[str, Operation] = Field(default_factory=dict)
    source: str | None = None  # where the declaration came from (file, URL)
    warnings: list[str] = Field(default_factory=list)  # what the source has and we can't use
