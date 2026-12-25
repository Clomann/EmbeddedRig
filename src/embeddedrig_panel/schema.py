"""Form fields from a tool's JSON input schema, and parsing what the user typed into them."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

_PRIMITIVES = ("string", "integer", "number", "boolean")


@dataclass(frozen=True)
class Field:
    name: str
    kind: str  # one of _PRIMITIVES, "enum" or "json" (objects, arrays, unions, anything)
    required: bool
    default: Any = None
    choices: tuple[Any, ...] = ()
    description: str = ""


def fields(schema: dict[str, Any]) -> list[Field]:
    """One field per property, required ones first, each in schema order."""
    required = set(schema.get("required", []))
    out = [_field(name, prop, name in required) for name, prop in schema.get("properties", {}).items()]
    return sorted(out, key=lambda f: not f.required)


def _field(name: str, prop: dict[str, Any], required: bool) -> Field:
    description = prop.get("description", "")
    default = prop.get("default")
    variants = [v for v in prop.get("anyOf", [prop]) if v.get("type") != "null"]
    if len(variants) == 1 and "enum" in variants[0]:
        return Field(name, "enum", required, default, tuple(variants[0]["enum"]), description)
    types = [v.get("type") for v in variants]
    kind = types[0] if len(types) == 1 and types[0] in _PRIMITIVES else "json"
    return Field(name, kind, required, default, (), description)


def parse(field: Field, text: str) -> Any:
    """The typed value for ``text``; raises ``ValueError`` with a message for the user."""
    text = text.strip()
    if field.kind == "string":
        return text
    if field.kind == "integer":
        try:
            return int(text, 0)
        except ValueError:
            raise ValueError(f"{field.name}: not an integer: {text!r}") from None
    if field.kind == "number":
        try:
            return float(text)
        except ValueError:
            raise ValueError(f"{field.name}: not a number: {text!r}") from None
    if field.kind == "boolean":
        return text.lower() in ("1", "true", "yes", "on")
    try:
        return json.loads(text)
    except ValueError:
        return text  # plain words are a string, so "body: hello" needs no quotes
