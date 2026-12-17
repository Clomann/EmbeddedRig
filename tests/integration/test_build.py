"""The dummy target's build through the factory-selected command backend."""

from __future__ import annotations

import pytest

from embedmcp.core.errors import NotSupported
from embedmcp.simulators.dummy_device.image import parse_image


def test_dummy_build_variants(lab):
    target = lab.targets.get("dummy-device")
    build = lab.factory.create(
        "backends", kind="build", driver="command", config=target.profile.capabilities["build"].params
    )
    declared = build.artifacts()["image_bin"]
    assert not declared.exists()

    # A/B: default build and the v2 variant produce different firmware versions
    a = build.build()
    assert a.ok, a.log
    assert a.artifacts["image_bin"] == declared and parse_image(declared.read_bytes()).version == "1.0.0"
    b = build.build("v2")
    assert b.ok and parse_image(declared.read_bytes()).version == "2.0.0"

    broken = build.build("broken")
    assert not broken.ok and broken.artifacts == {}
    assert "invalid version" in broken.log and "[exit code 2]" in broken.log
    with pytest.raises(NotSupported):
        build.build("nope")
