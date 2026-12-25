"""Operations declared in YAML API profiles."""

from __future__ import annotations

from typing import Any

from pydantic import ValidationError

from embeddedrig.core.errors import ConfigError
from embeddedrig.device.api.operations import ApiSpec, Operation
from embeddedrig.device.api.providers.base import ApiProvider


class YamlApiProvider(ApiProvider):
    def load(self, data: dict[str, Any], source: str) -> ApiSpec:
        name = data.get("api")
        if not isinstance(name, str):
            raise ConfigError(f"{source}: missing 'api' name")
        ops_raw = data.get("operations") or {}
        if not isinstance(ops_raw, dict):
            raise ConfigError(f"{source}: 'operations' must be a mapping")
        operations: dict[str, Operation] = {}
        for op_name, body in ops_raw.items():
            try:
                operations[op_name] = Operation(name=op_name, **(body or {}))
            except (ValidationError, TypeError) as exc:
                raise ConfigError(f"{source}: operation '{op_name}': {exc}") from exc
        return ApiSpec(name=name, operations=operations, source=source)
