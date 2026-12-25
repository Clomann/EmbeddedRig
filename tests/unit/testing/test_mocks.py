from pathlib import Path

from embeddedrig.core.factory import Factory
from embeddedrig.core.host import HostContext
from embeddedrig.device.transports.base import Response
from embeddedrig.device.updaters.base import ImageInfo
from embeddedrig.testing import (
    MockRequestTransport,
    MockStreamTransport,
    MockUpdater,
    RecordingBackend,
    mock_registry,
)

CTX = HostContext(os="darwin")


def test_recording_backend_records_calls():
    b = RecordingBackend({}, CTX)
    b.reset("soft")
    b.write_memory(0x10, b"\x01")
    assert [c[0] for c in b.calls] == ["reset", "write_memory"]


def test_stream_transport_replies_and_feeds():
    t = MockStreamTransport({"reply": lambda sent: b"OK\r\n" if sent == b"ping\r\n" else b""})
    t.open()
    t.send(b"ping\r\n")
    t.feed(b"EVT x\r\n")
    assert t.receive(0.1) == b"OK\r\nEVT x\r\n" and t.receive(0.1) == b""


def test_request_transport_routes():
    t = MockRequestTransport({"routes": {("GET", "/api/version"): Response(200, b'{"firmware":"1.0"}')}})
    assert t.request("get", "/api/version").status == 200
    assert t.request("GET", "/nope").status == 404
    assert t.requests[0][:2] == ("get", "/api/version")


def test_updater_reports_progress_and_failure():
    image = ImageInfo(Path("x.bin"), 3, 0, "1.1")
    seen = []
    ok = MockUpdater({}, CTX).update(image, None, lambda p, f, m: seen.append((p, f)))
    assert ok.ok and ok.new_version == "1.1" and seen[-1] == ("check", 1.0)
    bad = MockUpdater({"fail_at": "verify"}, CTX).update(image, None)
    assert not bad.ok and bad.failed_phase == "verify"


def test_mock_registry_is_selectable():
    f = Factory(mock_registry(), CTX)
    assert f.select("backends", kind="flash").implementation.name == "mock"
    assert f.select("updaters", driver="mock").ok
