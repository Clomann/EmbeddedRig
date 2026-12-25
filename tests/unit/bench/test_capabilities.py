import pytest

from embeddedrig.bench.backends.base import Backend
from embeddedrig.bench.capabilities import CAPABILITY_INTERFACES, Flasher
from embeddedrig.core.errors import NotSupported
from embeddedrig.core.host import HostContext


def test_every_kind_maps_to_an_abstract_interface():
    for kind, iface in CAPABILITY_INTERFACES.items():
        assert getattr(iface, "__abstractmethods__", None), kind


def test_backend_returns_itself_for_provided_capabilities():
    class B(Backend):
        PROVIDES = frozenset({"flash"})

    b = B({}, HostContext(os="darwin"))
    assert b.capability("flash") is b
    with pytest.raises(NotSupported):
        b.capability("scope")


def test_interfaces_cannot_be_instantiated():
    with pytest.raises(TypeError):
        Flasher()  # type: ignore[abstract]
