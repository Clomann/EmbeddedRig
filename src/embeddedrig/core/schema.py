"""Argument and result validation against an operation's JSON schemas.

Text protocols return strings; ``coerce`` turns them into the numbers and booleans the
schema asks for before validating, so ``hw=1`` over serial and ``"hw_rev": 1`` over REST
compare equal.
"""

from __future__ import annotations

from typing import Any

from jsonschema import Draft202012Validator
from jsonschema.exceptions import best_match

from embeddedrig.core.errors import InvalidArgument, ResultInvalid


def validate_args(schema: dict[str, Any], args: dict[str, Any], op: str) -> dict[str, Any]:
    """Return ``args`` with defaults filled in; ``InvalidArgument`` if they don't fit."""
    filled = {k: v["default"] for k, v in schema.get("properties", {}).items() if "default" in v} | args
    error = best_match(Draft202012Validator(schema).iter_errors(filled))
    if error is not None:
        where = "/".join(str(p) for p in error.absolute_path) or "args"
        raise InvalidArgument(f"{op}: {where}: {error.message}", schema=schema)
    return filled


def check_result(schema: dict[str, Any] | None, value: Any, op: str) -> Any:
    """Coerce ``value`` to ``schema`` and validate it; ``ResultInvalid`` if it doesn't fit."""
    if not schema:
        return value
    value = coerce(value, schema)
    error = best_match(Draft202012Validator(schema).iter_errors(value))
    if error is not None:
        where = "/".join(str(p) for p in error.absolute_path) or "result"
        raise ResultInvalid(f"{op}: {where}: {error.message}", result=value, schema=schema)
    return value


def coerce(value: Any, schema: dict[str, Any]) -> Any:
    kind = schema.get("type")
    if isinstance(value, dict):
        props = schema.get("properties") or {}
        return {k: coerce(v, props[k]) if k in props else v for k, v in value.items()}
    if isinstance(value, list) and isinstance(schema.get("items"), dict):
        return [coerce(v, schema["items"]) for v in value]
    if not isinstance(value, str):
        return value
    try:
        if kind == "integer":
            return int(value, 0)
        if kind == "number":
            return float(value)
    except ValueError:
        return value
    if kind == "boolean" and value.lower() in ("true", "false", "1", "0", "on", "off"):
        return value.lower() in ("true", "1", "on")
    return value
