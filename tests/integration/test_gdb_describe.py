"""target_describe tells an external debugger where the target's GDB server is and which ELF
has the symbols (decision 0003), from the target profile's ``gdb`` block, without a lease."""

from __future__ import annotations

import shutil

import pytest
from helpers import REPO_PROFILES

TARGET = "dummy-device"


@pytest.fixture
def profiles(tmp_path):
    root = tmp_path / "profiles"
    shutil.copytree(REPO_PROFILES, root)
    target = root / "targets" / "dummy-device.yaml"
    # the dummy bench's probe stands in for a GDB server host; the "ELF" is the build's image
    target.write_text(target.read_text() + "\ngdb: { resource: probe, port: 3333, elf: image_bin }\n")
    return root


def test_describe_reports_the_gdb_server_and_the_elf(mcp, lab):
    gdb = mcp("target_describe", target=TARGET)["data"]["gdb"]
    assert gdb["address"] == "127.0.0.1:3333"
    assert gdb["elf"].endswith("build/dummy.bin") and gdb["elf_exists"] is False
    assert lab.lease_status().data["targets"][TARGET] is None  # describing takes no lease

    assert mcp("build", target=TARGET)["ok"]
    gdb = mcp("target_describe", target=TARGET)["data"]["gdb"]
    assert gdb["elf_exists"] is True
