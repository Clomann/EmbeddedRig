#!/bin/bash
# Check the tool containers: start the one for ESP boards and let EmbeddedRig run esptool in it over
# SSH. Needs the running bench (docker compose up), but no board.
set -euo pipefail
cd "$(dirname "$0")/.."
compose() { docker compose -f compose.yml -f compose.hardware.yml --profile esp "$@"; }
compose up --build --wait --quiet-pull --no-deps esp-tools
compose exec -T embeddedrig python - <<'PY'
from embeddedrig.bench.tool_host import ToolHost

host = ToolHost({"ssh": "tools@esp-tools", "login": "/run/tool-login"})
assert host.missing("esptool") is None, host.missing("esptool")
done = host.run(["esptool", "version"], timeout=30)
assert done.returncode == 0, done
print(f"esptool on {host}: {done.stdout.split()[-1]}")
PY
compose rm --stop --force esp-tools
echo "Tool containers work."
