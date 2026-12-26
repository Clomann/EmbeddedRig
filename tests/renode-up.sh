#!/bin/bash
# Start a Renode for the tests marked `renode` on this Linux machine, such as a CI runner:
#
#   tests/renode-up.sh && pytest --run-renode -m renode
#
# It downloads Renode's portable build once (version and SHA-256 below), and prepares the
# simulated Ethernet that the dummy firmware's REST API needs: the TAP device tap0
# (192.0.2.2/24) and a forward from 127.0.0.1:8080 to the firmware's 192.0.2.1:80. Needs sudo
# (or root), curl, ip and socat. Renode's output goes to $RENODE_DIR/renode.log.
set -euo pipefail

VERSION=1.16.1
SHA256=00e113cdbd0f5354cf2f64bbe3f5a070d8958409542fca66e45ac97d982938c0
RENODE_DIR=${RENODE_DIR:-$HOME/.cache/embeddedrig-renode}

root() { if [ "$(id -u)" = 0 ]; then "$@"; else sudo "$@"; fi; }
listens() { (exec 3<>"/dev/tcp/127.0.0.1/$1") 2>/dev/null; }

if listens 1234; then echo "port 1234 is taken: is a Renode running?" >&2; exit 1; fi

app=$RENODE_DIR/$VERSION
if [ ! -x "$app/renode" ]; then
    mkdir -p "$app"
    archive=$RENODE_DIR/renode.tar.gz
    curl -fsSL --retry 3 -o "$archive" \
        "https://github.com/renode/renode/releases/download/v$VERSION/renode-$VERSION.linux-portable-dotnet.tar.gz"
    echo "$SHA256  $archive" | sha256sum -c --quiet
    tar -xzf "$archive" -C "$app" --strip-components=1
    rm "$archive"
fi

if ! ip link show tap0 >/dev/null 2>&1; then root ip tuntap add dev tap0 mode tap user "$(id -un)"; fi
root ip addr replace 192.0.2.2/24 dev tap0
root ip link set tap0 up

nohup socat TCP-LISTEN:8080,bind=127.0.0.1,fork,reuseaddr TCP:192.0.2.1:80 </dev/null >"$RENODE_DIR/socat.log" 2>&1 &
# .NET would need the ICU package for languages; Renode does without.
DOTNET_SYSTEM_GLOBALIZATION_INVARIANT=1 nohup "$app/renode" --disable-xwt --port 1234 </dev/null >"$RENODE_DIR/renode.log" 2>&1 &
renode=$!
for _ in $(seq 60); do
    if listens 1234; then echo "Renode $VERSION is up (process $renode)"; exit 0; fi
    kill -0 "$renode" 2>/dev/null || break
    sleep 1
done
echo "Renode did not start:" >&2
tail -20 "$RENODE_DIR/renode.log" >&2
exit 1
