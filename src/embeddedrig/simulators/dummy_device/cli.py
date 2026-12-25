"""``embeddedrig-dummy-device``: run the simulator, build a dummy firmware image, or install fake
``probe-rs`` / ``openocd`` executables that flash it."""

from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path

from embeddedrig.simulators.dummy_device import FACTORY_VERSION, DummyDeviceSimulator
from embeddedrig.simulators.dummy_device.fake_tools import install_fake_tools
from embeddedrig.simulators.dummy_device.image import build_image

DEFAULT_PROBE_PORT = 4555
DEFAULT_OPENOCD_PORT = 4556  # not OpenOCD's 6666, so a real OpenOCD can run beside it
DEFAULT_HTTP_PORT = 8080


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="embeddedrig-dummy-device", description=__doc__)
    sub = p.add_subparsers(dest="command")
    run = sub.add_parser("run", help="run the simulator (default)")
    run.add_argument("--probe-port", type=int, default=DEFAULT_PROBE_PORT, help="0: any free port")
    run.add_argument("--openocd-port", type=int, default=DEFAULT_OPENOCD_PORT, help="fake OpenOCD Tcl port; 0: any free port")
    run.add_argument("--http-port", type=int, default=DEFAULT_HTTP_PORT, help="REST API; 0: any free port")
    run.add_argument("--fw-version", default=FACTORY_VERSION, help="version of the factory image")
    run.add_argument("--env-file", type=Path, help="also write the environment variables here")
    image = sub.add_parser("image", help="build a dummy firmware image")
    image.add_argument("--out", type=Path, required=True)
    image.add_argument(
        "--version",
        default=os.environ.get("DUMMY_FW_VERSION", "1.0.0"),
        help="firmware version (default: $DUMMY_FW_VERSION or 1.0.0)",
    )
    image.add_argument("--size", type=int, default=16 * 1024)
    fake = sub.add_parser("fake-tools", help="write fake probe-rs and openocd wrappers (POSIX)")
    fake.add_argument("--dir", type=Path, required=True, help="put this directory first on PATH")
    fake.add_argument("--probe-port", type=int, default=DEFAULT_PROBE_PORT)
    return p


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if args.command == "image":
        try:
            data = build_image(args.version, args.size)
        except ValueError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_bytes(data)
        print(f"wrote {args.out} (fw {args.version}, {len(data)} bytes)")
        return 0

    if args.command == "fake-tools":
        directory = install_fake_tools(args.dir.resolve(), args.probe_port)
        print(f'export PATH="{directory}:$PATH"')
        return 0

    probe_port = getattr(args, "probe_port", DEFAULT_PROBE_PORT)
    openocd_port = getattr(args, "openocd_port", DEFAULT_OPENOCD_PORT)
    http_port = getattr(args, "http_port", DEFAULT_HTTP_PORT)
    fw_version = getattr(args, "fw_version", FACTORY_VERSION)
    with DummyDeviceSimulator(
        probe_port=probe_port, openocd_port=openocd_port, http_port=http_port, fw_version=fw_version
    ) as sim:
        lines = [f"export {k}={v}" for k, v in sim.env().items()]
        print("\n".join(lines), flush=True)
        if getattr(args, "env_file", None):
            args.env_file.write_text("\n".join(lines) + "\n")
        try:
            while True:
                time.sleep(3600)
        except KeyboardInterrupt:
            return 0


if __name__ == "__main__":
    sys.exit(main())
