#!/bin/bash
# Install a wheel into an empty environment and use it as a new user would, on the simulated device:
#   tests/check-package.sh dist/embeddedrig-*.whl
set -euo pipefail
wheel=$(realpath "$1")
work=$(mktemp -d)
simulator=
trap '[ -z "$simulator" ] || kill $simulator; rm -rf "$work"' EXIT
cd "$work"
python3 -m venv venv
venv/bin/pip install -q "embeddedrig[serial,http] @ file://$wheel"
export PATH="$work/venv/bin:$PATH" EMBEDDEDRIG_STATE_DIR="$work/state"

embeddedrig --version
embeddedrig-dummy-device run --http-port 0 --probe-port 0 --openocd-port 0 --env-file "$work/device.env" >/dev/null &
simulator=$!
for _ in $(seq 50); do [ ! -s device.env ] || break; sleep 0.2; done
. ./device.env
embeddedrig targets | head -1
embeddedrig ensure-state dummy-device app | head -1
embeddedrig console dummy-device send version --expect 'fw=\S+' | head -1
echo "The package works."
