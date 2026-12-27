#!/bin/bash
# Load bench.cfg in the openocd image without a probe, for a chip with one core and for both
# cores of an STM32H7, and check the GDB ports.
set -euo pipefail
cd "$(dirname "$0")"
docker build -q -t embeddedrig-openocd:local .

check() { # the expected ports; then OpenOCD's settings
    local expected=$1 ports setting
    shift
    local env=()
    for setting; do env+=(-e "$setting"); done
    ports=$(docker run --rm --network none "${env[@]}" embeddedrig-openocd:local \
        openocd -f /etc/openocd/embeddedrig/bench.cfg \
        -c 'foreach t [target names] {echo "$t=[$t cget -gdb-port]"}' -c shutdown 2>&1) ||
        { echo "$ports" >&2; exit 1; }
    ports=$(grep = <<<"$ports" | grep -v =disabled | xargs)
    [ "$ports" = "$expected" ] || { echo "GDB ports: '$ports' instead of '$expected'" >&2; exit 1; }
    echo "$ports"
}

check "stm32f4x.cpu=3333" \
    OPENOCD_INTERFACE_CFG=interface/stlink.cfg OPENOCD_TARGET_CFG=target/stm32f4x.cfg
check "stm32h7x.cpu0=3333 stm32h7x.cpu1=3334" \
    OPENOCD_INTERFACE_CFG=interface/stlink-dap.cfg OPENOCD_TARGET_CFG=target/stm32h7x.cfg OPENOCD_DUAL_CORE=1
