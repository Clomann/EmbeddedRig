import pytest

from embeddedrig.device.protocols.base import DeviceProtocol
from embeddedrig.device.transports.base import RequestTransport, StreamTransport
from embeddedrig.device.updaters.base import PHASES, Updater


def test_transport_kinds():
    assert StreamTransport.KIND == "stream"
    assert RequestTransport.KIND == "request"


def test_update_phases_are_fixed_and_ordered():
    assert PHASES == ("prepare", "upload", "verify", "activate", "reconnect", "check")


@pytest.mark.parametrize("iface", [StreamTransport, RequestTransport, DeviceProtocol, Updater])
def test_interfaces_are_abstract(iface):
    assert iface.__abstractmethods__
