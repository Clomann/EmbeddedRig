"""Every package and module of the skeleton imports cleanly."""
import importlib
import pkgutil

import embeddedrig


def test_all_modules_import():
    names = [m.name for m in pkgutil.walk_packages(embeddedrig.__path__, "embeddedrig.")]
    assert names, "no modules found"
    for name in names:
        importlib.import_module(name)


def test_profiles_parse():
    import pathlib

    import yaml

    root = pathlib.Path(__file__).resolve().parents[2] / "profiles"
    files = sorted(root.rglob("*.yaml"))
    assert files
    for f in files:
        assert isinstance(yaml.safe_load(f.read_text()), dict), f
