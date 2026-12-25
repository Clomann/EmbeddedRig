from embeddedrig.core.errors import NoDriverAvailable, Rejection, UnknownTarget
from embeddedrig.core.results import Artifact, Result


def test_success_serializes_to_convention():
    r = Result.success("done", {"x": 1}, artifacts=[Artifact(name="log", uri="embeddedrig://t/log")])
    d = r.to_dict()
    assert d["ok"] is True
    assert d["summary"] == "done"
    assert d["data"] == {"x": 1}
    assert d["artifacts"][0]["uri"] == "embeddedrig://t/log"
    assert d["warnings"] == [] and d["error"] is None


def test_failure_carries_error_code_and_details():
    err = NoDriverAvailable(
        "flash", [Rejection("probe-rs", "executable 'probe-rs' not found")]
    )
    d = Result.failure(err).to_dict()
    assert d["ok"] is False
    assert d["error"]["code"] == "no_driver_available"
    assert d["error"]["details"]["rejected"] == [
        {"name": "probe-rs", "reason": "executable 'probe-rs' not found"}
    ]
    assert "probe-rs" in d["summary"]


def test_error_without_details_omits_them():
    assert UnknownTarget("nope").to_dict() == {"code": "unknown_target", "message": "nope"}
