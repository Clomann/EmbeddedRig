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

# A further core that doesn't answer is left out, and the reset still runs. The core here is a
# stand-in, as OpenOCD's own need a probe.
out=$(docker run --rm --network none -e OPENOCD_INTERFACE_CFG=interface/stlink-dap.cfg \
    -e OPENOCD_TARGET_CFG=target/stm32h7x.cfg -e OPENOCD_DUAL_CORE=1 embeddedrig-openocd:local \
    openocd -f /etc/openocd/embeddedrig/bench.cfg \
    -c 'proc core {what args} { echo "core $what $args"; if {$what eq "arp_examine"} { error "no answer" }
            return [expr {$what eq "examine_deferred"}] }' \
    -c 'proc bench_process_reset {mode} { echo "reset $mode" }' \
    -c 'set bench_further_cores core; ocd_process_reset halt; shutdown' 2>&1) || { echo "$out" >&2; exit 1; }
steps=$(grep -E "^(core (configure|arp_wait)|reset )" <<<"$out" | xargs)
[ "$steps" = "core configure -defer-examine reset halt" ] || { echo "$out" >&2; exit 1; }
