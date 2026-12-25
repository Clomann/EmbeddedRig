"""EmbeddedRig: generic automation for embedded integration tests (MCP server, pytest plugin, CLI)."""

from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version("embeddedrig")
except PackageNotFoundError:  # running from a source tree without installation
    __version__ = "0.0.0"
