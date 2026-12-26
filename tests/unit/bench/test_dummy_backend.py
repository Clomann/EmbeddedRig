import pytest

from embeddedrig.bench.backends.dummy import DummyBackend
from embeddedrig.core.errors import NotSupported
from embeddedrig.core.factory import Factory, Registry
from embeddedrig.core.host import HostContext


@pytest.fixture
def dummy():
    return DummyBackend({}, HostContext(os="darwin"))


def test_flash_and_reset(dummy, tmp_path):
    image = tmp_path / "app.bin"
    image.write_bytes(b"\x01\x02\x03")
    report = dummy.flash(image)
    assert report.bytes_written == 3 and dummy.image_sha256
    dummy.reset("halt")
    assert dummy.reset_count == 2 and dummy.halted  # flashing resets too


def test_memory_roundtrip(dummy):
    dummy.write_memory(0x20000000, b"\xde\xad")
    assert dummy.read_memory(0x20000000, 3) == b"\xde\xad\x00"


def test_scope_measure(dummy):
    assert dummy.measure(1, "frequency") == 1000.0
    with pytest.raises(NotSupported):
        dummy.measure(1, "jitter")
    assert dummy.screenshot().startswith(b"\x89PNG")


def test_registered_and_last_resort_for_auto():
    reg = Registry.from_entry_points()
    assert reg.get("backends", "dummy") is not None
    sel = Factory(reg, HostContext(os="darwin")).select("backends", kind="flash", driver="auto")
    assert sel.implementation.name == "dummy"
