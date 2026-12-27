#!/bin/bash
# Check the running example bench (docker compose up --build --wait) from outside: flash the dummy
# firmware into Renode, then use its console, REST API and debugger, and call the MCP server.
# Needs curl. Also shows what a first session looks like.
set -euo pipefail
cd "$(dirname "$0")"

VERSION=0.3.0
SHA256=5aebd77a02b2ec088ae8d0c8740e4003e5cc985d658529fe31d923e8c5f83a4b
TARGET=dummy-firmware-renode
image=dummy-firmware-$VERSION.hex
workspace=${WORKSPACE:-./workspace}

# The CLI prints a summary, then the result as JSON: keep the summary
rig() { docker compose exec -T embeddedrig embeddedrig "$@" | sed '/^{$/,/^}$/d'; }
step() { echo "== $*"; }

if [ ! -f "$workspace/$image" ]; then
    curl -fsSL --retry 3 -o "$workspace/$image" \
        "https://github.com/Clomann/EmbeddedMCP-Renode-Dummy-Firmware/releases/download/v$VERSION/$image"
fi
echo "$SHA256  $workspace/$image" | sha256sum -c --quiet

step "the simulated bench is there"
rig bench-status renode
step "flash, then boot until the console and the REST API answer"
rig flash $TARGET --image "/workspace/$image"
rig ensure-state $TARGET app
step "debug: halt, read the registers, run on"
rig debug $TARGET halt regs

step "the MCP server, on the published port"
url=http://127.0.0.1:${EMBEDDEDRIG_PORT:-8765}/mcp
curl -fsS "$url" -H 'Content-Type: application/json' -H 'Accept: application/json, text/event-stream' -d '{
    "jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
        "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "smoke-test", "version": "0"}}}' |
    grep -o '"serverInfo":{[^}]*}'
docker compose exec -T embeddedrig python - $TARGET "$VERSION" <<'PY'
import asyncio, sys
from mcp import Client

async def main(target, version):
    async with Client("http://127.0.0.1:8765/mcp") as client:
        for via in ("rest", "test_api"):
            result = await client.call_tool("device_call", {"target": target, "op": "get_version", "via": via})
            text = result.content[0].text
            assert version in text, text
            print(f"get_version over {via}: {version}")

asyncio.run(main(*sys.argv[1:]))
PY
echo "The bench works."
