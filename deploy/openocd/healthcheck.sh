#!/usr/bin/env bash
# Healthy when OpenOCD answers "version" on its Tcl port. Tcl RPC messages end
# with the byte 0x1a.
set -euo pipefail
exec 3<>/dev/tcp/127.0.0.1/6666
printf 'version\x1a' >&3
IFS= read -r -t 3 -d $'\x1a' reply <&3
[[ $reply == *"Open On-Chip Debugger"* ]]
