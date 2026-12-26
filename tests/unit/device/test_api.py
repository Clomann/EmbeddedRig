import pathlib

import pytest
import yaml

from embeddedrig.core.errors import ConfigError, InvalidArgument, NotSupported
from embeddedrig.device.api.bindings import resolve_binding
from embeddedrig.device.api.operations import Operation, OperationKind
from embeddedrig.device.api.providers.yaml_provider import YamlApiProvider
from embeddedrig.device.protocols.templates import fill

DUMMY_API = pathlib.Path(__file__).resolve().parents[3] / "profiles/apis/dummy-device.yaml"


def op(**bindings):
    return Operation(name="get_version", kind="read", bindings=bindings)


def test_yaml_provider_loads_dummy_api():
    spec = YamlApiProvider().load(yaml.safe_load(DUMMY_API.read_text()), str(DUMMY_API))
    assert spec.name == "dummy-device"
    assert spec.operations["set_mode"].kind is OperationKind.COMMAND
    assert spec.operations["set_mode"].args_schema()["required"] == ["mode"]
    assert spec.operations["get_version"].describe()["interfaces"] == ["rest", "test_api"]


def test_yaml_provider_rejects_bad_kind():
    with pytest.raises(ConfigError, match="operation 'x'"):
        YamlApiProvider().load({"api": "a", "operations": {"x": {"kind": "teleport"}}}, "a.yaml")


def test_resolve_prefers_via_then_default_then_single():
    o = op(rest={"path": "/v"}, test_api={"send": "version"})
    assert resolve_binding(o, via="test_api", default="rest")[0] == "test_api"
    assert resolve_binding(o, default="rest")[0] == "rest"
    assert resolve_binding(op(test_api={}), default="rest")[0] == "test_api"


def test_resolve_errors_name_available_interfaces():
    o = op(rest={}, test_api={})
    with pytest.raises(NotSupported) as exc:
        resolve_binding(o, via="ble")
    assert exc.value.details["available"] == ["rest", "test_api"]
    with pytest.raises(NotSupported, match="explicit interface"):
        resolve_binding(o)


def test_optional_argument_is_left_out_when_not_given():
    o = Operation(name="set", kind="command", args={"mode": {}, "tag": {}, "n": {"default": 1}}, optional=["tag"])
    assert o.args_schema()["required"] == ["mode"]
    template = {"mode": "{mode}", "tag": "{tag?}", "all": ["{mode}", "{tag?}"], "text": "{mode}{tag?}"}
    assert fill(template, {"mode": "a"}) == {"mode": "a", "all": ["a"], "text": "a"}
    assert fill(template, {"mode": "a", "tag": None})["tag"] is None
    with pytest.raises(InvalidArgument, match="missing argument 'mode'"):
        fill(template, {"tag": "b"})
