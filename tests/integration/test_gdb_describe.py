"""target_describe tells an external debugger where the target's GDB server is and which ELF
has the symbols (decision 0003), from the target profile's ``gdb`` block, without a lease;
for a target with several cores, one server per core."""

from __future__ import annotations

import shutil

import pytest
from helpers import REPO_PROFILES

TARGET = "dummy-device"
DUAL = "dummy-dual-core"


@pytest.fixture
def profiles(tmp_path):
    root = tmp_path / "profiles"
    shutil.copytree(REPO_PROFILES, root)
    target = root / "targets" / "dummy-device.yaml"
    # the dummy bench's probe stands in for a GDB server host; the "ELF" is the build's image
    text = target.read_text()
    gdb = "gdb: { resource: probe, port: 3333 }\n"
    assert f"target: {TARGET}\n" in text and gdb in text
    target.write_text(text.replace(gdb, "gdb: { resource: probe, port: 3333, elf: image_bin }\n"))
    # the same device as if it had two cores, each with its own GDB port; one names a
    # resource the bench doesn't have
    (root / "targets" / f"{DUAL}.yaml").write_text(
        text.replace(f"target: {TARGET}\n", f"target: {DUAL}\n").replace(
            gdb, "gdb:\n  main: { resource: probe, port: 3333, elf: image_bin }\n  second: { resource: missing, port: 3334 }\n"
        )
    )
    return root


def test_describe_reports_the_gdb_server_and_the_elf(mcp, lab):
    gdb = mcp("target_describe", target=TARGET)["data"]["gdb"]
    assert gdb["address"] == "127.0.0.1:3333"
    assert gdb["elf"].endswith("build/dummy.bin") and gdb["elf_exists"] is False
    assert lab.lease_status().data["targets"][TARGET] is None  # describing takes no lease

    assert mcp("build", target=TARGET)["ok"]
    gdb = mcp("target_describe", target=TARGET)["data"]["gdb"]
    assert gdb["elf_exists"] is True


def test_describe_reports_one_gdb_server_per_core(mcp):
    res = mcp("target_describe", target=DUAL)
    gdb = res["data"]["gdb"]
    assert set(gdb) == {"main", "second"}
    assert gdb["main"]["address"] == "127.0.0.1:3333" and gdb["main"]["elf"].endswith("build/dummy.bin")
    assert gdb["second"]["address"] is None and gdb["second"]["elf"] is None
    assert "gdb 'second': no bench resource 'missing'" in res["warnings"]
