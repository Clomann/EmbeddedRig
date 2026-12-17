"""embedmcp command-line entry point."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from embedmcp import __version__
from embedmcp.core.lab import Lab
from embedmcp.core.results import Result


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="embedmcp", description="Embedded integration test automation")
    p.add_argument("--version", action="version", version=f"embedmcp {__version__}")
    p.add_argument(
        "--profiles", type=Path, help="profiles directory (default: $EMBEDMCP_PROFILES or ./profiles)"
    )
    p.add_argument("--json", action="store_true", help="print the full result as JSON")
    sub = p.add_subparsers(dest="command", required=True)

    serve = sub.add_parser("serve", help="run the MCP server")
    serve.add_argument("--transport", choices=["stdio", "streamable-http"], default="stdio")
    sub.add_parser("targets", help="list targets")
    describe = sub.add_parser("describe", help="describe a target")
    describe.add_argument("target")
    status = sub.add_parser("bench-status", help="check bench resources")
    status.add_argument("bench", nargs="?")
    sub.add_parser("registry", help="list installed implementations")
    return p


def _print(result: Result, as_json: bool) -> int:
    if as_json:
        print(json.dumps(result.to_dict(), indent=2))
    else:
        print(("" if result.ok else "error: ") + result.summary)
        for w in result.warnings:
            print(f"  warning: {w}")
        if result.data is not None:
            print(json.dumps(result.data, indent=2))
    return 0 if result.ok else 1


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    from embedmcp.frontends.mcp_server.server import default_profiles_root, run

    profiles = args.profiles or default_profiles_root()
    if args.command == "serve":
        run(profiles, args.transport)
        return 0
    lab = Lab(profiles)
    if args.command == "targets":
        return _print(lab.list_targets(), args.json)
    if args.command == "describe":
        return _print(lab.describe_target(args.target), args.json)
    if args.command == "bench-status":
        return _print(lab.bench_status(args.bench), args.json)
    return _print(lab.registry_info(), args.json)


if __name__ == "__main__":
    sys.exit(main())
