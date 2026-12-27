from __future__ import annotations

from embeddedrig.bench.backends.command import CommandBackend
from embeddedrig.core.host import HostContext


def test_a_relative_script_is_looked_up_in_cwd(tmp_path, monkeypatch):
    """The project's own ``./build.sh`` is found wherever embeddedrig was started."""
    project, elsewhere = tmp_path / "project", tmp_path / "elsewhere"
    project.mkdir()
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    script = project / "build.sh"
    config = {"cmd": ["./build.sh"], "cwd": str(project), "artifacts": {"elf": "app.elf"}}
    ctx = HostContext.current()
    assert "build.sh' not found" in (CommandBackend.check_available(ctx, config) or "")

    script.write_text("#!/bin/sh\ntouch app.elf\n")
    script.chmod(0o755)
    assert CommandBackend.check_available(ctx, config) is None
    report = CommandBackend(config, ctx).build()
    assert report.ok and report.artifacts == {"elf": project / "app.elf"}, report.log
