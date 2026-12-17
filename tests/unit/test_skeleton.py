"""Every package and module of the skeleton imports cleanly."""
import importlib
import pkgutil

import embedmcp


def test_all_modules_import():
    names = [m.name for m in pkgutil.walk_packages(embedmcp.__path__, "embedmcp.")]
    assert names, "no modules found"
    for name in names:
        importlib.import_module(name)

