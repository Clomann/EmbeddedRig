"""Argument templates and result paths shared by the declarative protocols.

``"{name}"`` in a string is replaced by the argument's text; a string that is exactly
``"{name}"`` becomes the argument's value with its type (number, list, ...). ``"{name?}"`` is an
argument that may be missing: then the mapping entry or list item it fills is left out, and
inside a longer string it is empty. Result paths are a JSONPath subset: ``$``, ``$.a.b``,
``$.items[0].name``.
"""

from __future__ import annotations

import re
from typing import Any

from embeddedrig.core.errors import DeviceError, InvalidArgument

_FIELD = re.compile(r"\{(\w+)(\??)\}")
_STEP = re.compile(r"\.(\w+)|\[(\d+)\]")


MISSING: Any = object()  # what fill() returns for a template that is just a missing "{name?}"


def fill(template: Any, args: dict[str, Any]) -> Any:
    """Substitute arguments into a string, list or mapping template."""
    if isinstance(template, dict):
        filled = {k: fill(v, args) for k, v in template.items()}
        return {k: v for k, v in filled.items() if v is not MISSING}
    if isinstance(template, list):
        return [v for v in (fill(item, args) for item in template) if v is not MISSING]
    if not isinstance(template, str):
        return template
    whole = _FIELD.fullmatch(template)
    if whole:
        name, optional = whole.groups()
        return MISSING if optional and name not in args else _arg(args, name)
    return _FIELD.sub(
        lambda m: "" if m.group(2) and m.group(1) not in args else str(_arg(args, m.group(1))), template
    )


def _arg(args: dict[str, Any], name: str) -> Any:
    if name not in args:
        raise InvalidArgument(f"missing argument '{name}'", available=sorted(args))
    return args[name]


def select(data: Any, path: str) -> Any:
    """Value at a ``$``-path; ``DeviceError`` if the answer has no such field."""
    if not path.startswith("$"):
        raise DeviceError(f"result path must start with '$': {path}")
    value, pos = data, 1
    while pos < len(path):
        m = _STEP.match(path, pos)
        if m is None:
            raise DeviceError(f"unsupported result path {path}")
        key, index = m.group(1), m.group(2)
        try:
            value = value[key] if key is not None else value[int(index)]
        except (KeyError, IndexError, TypeError) as exc:
            raise DeviceError(f"the answer has no {path[: m.end()]}", answer=data) from exc
        pos = m.end()
    return value


def extract(data: Any, spec: Any) -> Any:
    """Apply a result spec: a path, a mapping of key to path, or ``None`` (whole answer)."""
    if spec is None:
        return data
    if isinstance(spec, str):
        return select(data, spec)
    if isinstance(spec, dict):
        return {k: extract(data, v) for k, v in spec.items()}
    raise DeviceError(f"unsupported result spec {spec!r}")
