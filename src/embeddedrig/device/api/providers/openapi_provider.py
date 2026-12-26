"""Operations generated from an OpenAPI 3 description of the device's REST API.

API profile::

    api: my-device
    provider: openapi
    document: openapi/my-device.yaml   # OpenAPI 3.0 or 3.1, YAML or JSON, relative to this file
    interface: rest                    # the interface the operations are bound to (default: rest)
    operations:                        # optional: more operations, or changes to imported ones
      get_version:
        bindings: { test_api: { send: "version", parse: 'fw=(?P<firmware>\\S+)' } }
      setMode: { name: set_mode }

(Keep the document out of ``apis/`` itself, where every YAML file is an API profile.)

An imported operation

- is called what its ``operationId`` says, else after its method and path (``get_api_status``);
- is a ``read`` for GET and a ``command`` for the rest; set ``kind: command`` for a GET that acts;
- takes its path, query and header parameters and the properties of a JSON object body as
  arguments; a body of another shape, or one with a property named like a parameter, is the
  argument ``body``. What the document doesn't require may be left out;
- checks its answer against the schema of the first 2xx JSON response, and accepts only the 2xx
  statuses the document lists.

The path in the first of ``servers`` goes in front of every path, so the network resource must not
repeat it as its ``base_path``. Logins (``security``) belong to the interface (``token``,
``headers``). Under ``operations``, a key replaces what was imported, except that ``args`` are
merged by argument and ``bindings`` by interface and key; ``name`` renames.

An operation that needs something ``rest-json`` can't do (a multipart body, a cookie, an answer
that isn't JSON) is left out with a warning.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import yaml
from pydantic import ValidationError

from embeddedrig.core.errors import ConfigError
from embeddedrig.device.api.operations import ApiSpec, Operation
from embeddedrig.device.api.providers.base import ApiProvider

METHODS = ("get", "put", "post", "patch", "delete")
_JSON = re.compile(r"(application/([\w.+-]*\+)?json|\*/\*|application/\*)\s*(;|$)", re.IGNORECASE)
_NOT_SCHEMA = ("example", "examples", "xml", "externalDocs", "discriminator", "nullable", "deprecated")
_BY_NAME = ("properties", "patternProperties", "$defs", "dependentSchemas")  # name -> schema


class _Unsupported(Exception):
    """This operation can't be carried out; the others can."""


class OpenApiProvider(ApiProvider):
    def load(self, data: dict[str, Any], source: str) -> ApiSpec:
        name, document = data.get("api"), data.get("document")
        if not isinstance(name, str):
            raise ConfigError(f"{source}: missing 'api' name")
        if not isinstance(document, str):
            raise ConfigError(f"{source}: missing 'document', the OpenAPI file")
        doc = _read(Path(self.config.get("folder") or ".") / document, source)
        interface, base = str(data.get("interface", "rest")), _base_path(doc)

        imported: dict[str, dict[str, Any]] = {}
        warnings: list[str] = []
        for path, item in (doc.get("paths") or {}).items():
            item = _deref(doc, item)
            for method in METHODS:
                if method not in item:
                    continue
                where = f"{method.upper()} {path}"
                op_name = _identifier(item[method].get("operationId") or f"{method}{path}")
                if op_name in imported:
                    raise ConfigError(f"{source}: {document}: two operations are called '{op_name}' ({where})")
                try:
                    body = _operation(doc, method, base + path, item)
                except _Unsupported as exc:
                    warnings.append(f"{document}: {where} left out: {exc}")
                    continue
                except (KeyError, TypeError, AttributeError, ValueError) as exc:
                    raise ConfigError(f"{source}: {document}: {where} is malformed: {exc!r}") from exc
                body["bindings"] = {interface: body.pop("binding")}
                imported[op_name] = body

        for op_name, change in (data.get("operations") or {}).items():
            if not isinstance(change, dict):
                raise ConfigError(f"{source}: operation '{op_name}': expected a mapping")
            body = _changed(imported.pop(op_name, {}), change)
            new_name = str(body.pop("name", op_name))
            if new_name in imported:
                raise ConfigError(f"{source}: operation '{op_name}': there is already a '{new_name}'")
            imported[new_name] = body

        operations: dict[str, Operation] = {}
        for op_name, body in imported.items():
            try:
                operations[op_name] = Operation(name=op_name, **body)
            except (ValidationError, TypeError) as exc:
                raise ConfigError(f"{source}: operation '{op_name}': {exc}") from exc
        return ApiSpec(name=name, operations=operations, source=source, warnings=warnings)


def _read(path: Path, source: str) -> dict[str, Any]:
    try:
        doc = yaml.safe_load(path.read_text())  # JSON is YAML too
    except (OSError, yaml.YAMLError) as exc:
        raise ConfigError(f"{source}: can't read the OpenAPI document {path}: {exc}") from exc
    version = str(doc.get("openapi") or doc.get("swagger") or "") if isinstance(doc, dict) else ""
    if not version.startswith("3."):
        found = f"version {version}" if version else "no 'openapi' version"
        raise ConfigError(f"{source}: {path.name} has {found}; OpenAPI 3 is needed (convert Swagger 2 first)")
    return doc


def _base_path(doc: dict[str, Any]) -> str:
    server = (doc.get("servers") or [{}])[0]
    url = str(server.get("url") or "")
    for name, variable in (server.get("variables") or {}).items():
        url = url.replace(f"{{{name}}}", str(variable.get("default", "")))
    return urlsplit(url).path.rstrip("/")


def _operation(doc: dict[str, Any], method: str, path: str, item: dict[str, Any]) -> dict[str, Any]:
    op = item[method]
    args: dict[str, Any] = {}
    optional: list[str] = []
    binding: dict[str, Any] = {"method": method.upper(), "path": path}

    def argument(name: str, schema: dict[str, Any], required: bool, description: str = "") -> str:
        """Declare an argument; returns its template."""
        if description and "description" not in schema:
            schema = {**schema, "description": description}
        args[name] = schema
        if required or "default" in schema:
            return f"{{{name}}}"
        optional.append(name)
        return f"{{{name}?}}"

    parameters = {}
    for raw in (item.get("parameters") or []) + (op.get("parameters") or []):  # the operation's own win
        param = _deref(doc, raw)
        parameters[param["name"], param["in"]] = param
    for (name, place), param in parameters.items():
        required = bool(param.get("required"))
        if place == "cookie":
            if required:
                raise _Unsupported(f"needs the cookie '{name}'")
            continue
        if place == "header" and name.lower() in ("accept", "content-type", "authorization"):
            continue  # OpenAPI: not parameters
        arg = _identifier(name)
        if arg in args:
            raise _Unsupported(f"two parameters are called '{arg}'")
        schema = _schema(doc, param.get("schema") or {})
        template = argument(arg, schema, required or place == "path", param.get("description", ""))
        if place == "path":
            binding["path"] = binding["path"].replace(f"{{{name}}}", template)
        else:
            binding.setdefault("query" if place == "query" else "headers", {})[name] = template

    if "requestBody" in op:
        body = _deref(doc, op["requestBody"])
        schema = _json_schema(doc, body.get("content") or {})
        if schema is None:
            raise _Unsupported(f"its body is {_types(body)}, not JSON")
        fields = _fields(schema)
        if fields and not any(_identifier(name) in args for name in fields):
            needed = schema.get("required") or []
            binding["body"] = {
                name: argument(_identifier(name), field, name in needed) for name, field in fields.items()
            }
        elif "body" in args:
            raise _Unsupported("a parameter is called 'body', like its body")
        else:
            binding["body"] = argument("body", schema, bool(body.get("required")), body.get("description", ""))

    result = None
    ok_status = []
    for status, raw in (op.get("responses") or {}).items():
        if not str(status).startswith("2"):
            continue
        response = _deref(doc, raw)
        if str(status).isdigit():
            ok_status.append(int(status))
        if content := response.get("content"):
            schema = _json_schema(doc, content)
            if schema is None:
                raise _Unsupported(f"it answers {_types(response)}, not JSON")
            result = schema if result is None else result
    if ok_status and "2XX" not in (op.get("responses") or {}):
        binding["ok_status"] = ok_status
    return {
        "kind": "read" if method == "get" else "command",
        "description": str(op.get("summary") or op.get("description") or "").strip(),
        "args": args, "optional": optional, "result": result or None, "binding": binding,
    }


def _json_schema(doc: dict[str, Any], content: dict[str, Any]) -> dict[str, Any] | None:
    """The schema of the JSON variant of a body, if it has one."""
    for media_type, media in content.items():
        if _JSON.match(media_type):
            return _schema(doc, (media or {}).get("schema") or {})
    return None


def _types(body: dict[str, Any]) -> str:
    return " or ".join(body.get("content") or {}) or "undeclared"


def _fields(schema: dict[str, Any]) -> dict[str, Any]:
    """The properties of a plain object that a client may send; empty for any other schema."""
    if any(key in schema for key in ("allOf", "anyOf", "oneOf", "not", "minProperties", "patternProperties")):
        return {}
    if schema.get("type", "object") != "object" or schema.get("additionalProperties"):
        return {}
    return {k: v for k, v in (schema.get("properties") or {}).items() if not v.get("readOnly")}


def _deref(doc: dict[str, Any], node: Any, seen: tuple[str, ...] = ()) -> Any:
    if not isinstance(node, dict) or "$ref" not in node:
        return node
    ref = str(node["$ref"])
    if not ref.startswith("#/"):
        raise ConfigError(f"OpenAPI document: {ref} is in another file; bundle the document into one first")
    if ref in seen:
        raise ConfigError(f"OpenAPI document: {ref} refers to itself")
    target: Any = doc
    for part in ref[2:].split("/"):
        part = part.replace("~1", "/").replace("~0", "~")
        if not isinstance(target, dict) or part not in target:
            raise ConfigError(f"OpenAPI document: {ref} not found")
        target = target[part]
    return _deref(doc, target, (*seen, ref))


def _schema(doc: dict[str, Any], node: Any, inside: tuple[str, ...] = ()) -> Any:
    """``node`` as a JSON schema that stands alone: references filled in (one inside itself
    becomes "anything"), and OpenAPI 3.0's own spellings turned into JSON Schema's."""
    if not isinstance(node, dict):
        return node  # True and False are schemas
    if "$ref" in node:
        ref = str(node["$ref"])
        if ref in inside:
            return {}
        rest = {k: v for k, v in node.items() if k != "$ref"}  # 3.1 allows keywords next to it
        return _schema(doc, {**_deref(doc, node), **rest}, (*inside, ref))
    out: dict[str, Any] = {}
    for key, value in node.items():
        if key in _NOT_SCHEMA or key.startswith("x-"):
            continue
        if key in _BY_NAME and isinstance(value, dict):
            out[key] = {name: _schema(doc, sub, inside) for name, sub in value.items()}
        elif key in ("allOf", "anyOf", "oneOf", "prefixItems"):
            out[key] = [_schema(doc, sub, inside) for sub in value]
        elif key in ("items", "additionalProperties", "not", "contains", "propertyNames", "if", "then", "else"):
            out[key] = _schema(doc, value, inside)
        else:
            out[key] = value
    for limit, exclusive in (("minimum", "exclusiveMinimum"), ("maximum", "exclusiveMaximum")):
        if out.get(exclusive) is True:  # 3.0: a flag on the limit
            out[exclusive] = out.pop(limit)
        elif out.get(exclusive) is False:
            del out[exclusive]
    if node.get("nullable"):
        outside = {k: out.pop(k) for k in ("default", "description") if k in out}
        return {"anyOf": [out, {"type": "null"}], **outside}
    if len(out.get("allOf") or []) == 1:  # 3.0's way to put a description next to a reference
        only = out.pop("allOf")[0]
        if not set(only) & set(out) - {"description", "default"}:
            return {**only, **out}
        out["allOf"] = [only]
    return out


def _identifier(name: str) -> str:
    return re.sub(r"\W+", "_", name, flags=re.ASCII).strip("_")


def _changed(op: dict[str, Any], change: dict[str, Any]) -> dict[str, Any]:
    out = {**op, **change}
    out["args"] = {**op.get("args", {}), **(change.get("args") or {})}
    bindings = dict(op.get("bindings", {}))
    for interface, binding in (change.get("bindings") or {}).items():
        bindings[interface] = {**bindings.get(interface, {}), **binding}
    out["bindings"] = bindings
    return out
