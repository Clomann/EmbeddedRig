# 0019: No login for the server in 1.0

- Status: proposed
- Date: 2026-12-29

## Context

`embeddedrig serve` over HTTP lets everyone who reaches it flash, reset and power the targets. It listens on
`127.0.0.1` by default, and the containers publish it on the host's loopback only. The
[roadmap](../../PLAN.md#roadmap-to-10) asks for a decision before 1.0.

Who can reach it then:

- **Someone with an account on the bench host**, directly or through an SSH tunnel. SSH is the login: with keys,
  one per person, that can be taken away again.
- **Another program on the host or on the machine with the tunnel.** It runs as somebody who may use the bench anyway.
- **A web page in a browser there**, which points its own name at `127.0.0.1` (DNS rebinding). This was possible with
  `--host 0.0.0.0`, as in the container.

## Options

| | For | Against |
|---|---|---|
| No login, SSH tunnel | Nothing to set up or leak; encrypted; accounts exist already | Every client needs a tunnel; everybody on the host can use the bench |
| One shared token | Simple; keeps out other users of the host | Without TLS it is readable in the network, so the tunnel stays; ends up in configuration files |
| OAuth, as MCP describes it | Users and rights of their own | Needs an identity provider and TLS; far more than a lab bench needs |

## Decision

- **No login in 1.0.** The way in from another machine is an SSH tunnel.
- **Host names are checked on every address**, not only on a local one. This closes the way through a web page.
- **A server on a network address says at its start** that it has no login.
- **Who needs a login puts a reverse proxy in front**, which also brings TLS, and names the proxy's host with
  `--allowed-host`.

## Consequences

- A token or OAuth can come later without a break: as an option, off by default. The MCP SDK has both sides of it.
- Leases aren't a protection against misuse: they keep processes apart, and all clients of one server share its leases.
- Don't put the server on a network where you don't trust everybody.
