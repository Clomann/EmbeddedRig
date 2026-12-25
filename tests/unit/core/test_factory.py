import pytest

from embeddedrig.core.errors import NoDriverAvailable
from embeddedrig.core.factory import Factory, Registry
from embeddedrig.core.host import HostContext
from embeddedrig.core.sessions import SessionPool


class Fast:
    PROVIDES = frozenset({"flash", "reset"})
    PRIORITY = 10

    def __init__(self, config, ctx):
        self.config = config


class NeedsExe:
    PROVIDES = frozenset({"flash"})
    REQUIRES_EXE = ("probe-rs",)


class LinuxOnly:
    PROVIDES = frozenset({"flash"})
    HOSTS = frozenset({"linux"})


class Unplugged:
    PROVIDES = frozenset({"flash"})

    @classmethod
    def check_available(cls, ctx, config):
        return "no probe with serial 123 connected"


class ScopeOnly:
    PROVIDES = frozenset({"scope"})


@pytest.fixture
def factory():
    reg = Registry()
    for name, cls in [
        ("fast", Fast),
        ("probe-rs", NeedsExe),
        ("linux-tool", LinuxOnly),
        ("unplugged", Unplugged),
        ("scope", ScopeOnly),
    ]:
        reg.register("backends", name, cls)
    return Factory(reg, HostContext(os="darwin", which=lambda exe: None))


def test_explicit_driver(factory):
    sel = factory.select("backends", kind="flash", driver="fast")
    assert sel.ok and sel.implementation.name == "fast" and sel.source == "explicit"


def test_prefer_order_with_reasons(factory):
    sel = factory.select(
        "backends", kind="flash", prefer=["probe-rs", "linux-tool", "unplugged", "scope", "nope", "fast"]
    )
    assert sel.implementation.name == "fast"
    reasons = {r.name: r.reason for r in sel.rejections}
    assert reasons == {
        "probe-rs": "executable 'probe-rs' not found on PATH",
        "linux-tool": "not supported on host OS 'darwin'",
        "unplugged": "no probe with serial 123 connected",
        "scope": "does not provide 'flash'",
        "nope": "not installed (no implementation registered under this name)",
    }


def test_auto_uses_priority_and_kind(factory):
    sel = factory.select("backends", kind="flash", driver="auto")
    assert sel.implementation.name == "fast" and sel.source == "auto"


def test_create_raises_with_all_reasons(factory):
    with pytest.raises(NoDriverAvailable) as exc:
        factory.create("backends", kind="flash", prefer=["probe-rs", "unplugged"])
    assert [r.name for r in exc.value.rejections] == ["probe-rs", "unplugged"]


def test_create_passes_config(factory):
    obj = factory.create("backends", kind="flash", driver="fast", config={"chip": "X"})
    assert obj.config == {"chip": "X"}


def test_nothing_installed_is_explained():
    sel = Factory(Registry(), HostContext(os="darwin")).select("transports", driver="auto")
    assert not sel.ok and "no implementation" in sel.rejections[0].reason


def test_unknown_group_is_rejected():
    with pytest.raises(ValueError):
        Registry().register("gizmos", "x", object)


def test_entry_points_register_builtins():
    reg = Registry.from_entry_points()
    assert reg.get("api_providers", "yaml") is not None
    assert reg.load_errors == []


def test_session_pool_reuses_and_closes():
    pool, made, closed = SessionPool(), [], []

    class S:
        def close(self):
            closed.append(self)

    def make():
        made.append(S())
        return made[-1]

    a = pool.get_or_create(("probe-rs", "stlink-a"), make)
    b = pool.get_or_create(("probe-rs", "stlink-a"), make)
    assert a is b and len(made) == 1
    assert pool.close_all() == [] and closed == [a]
