# EmbeddedMCP

Generic MCP server and test library for embedded integration tests: build, flash, console,
device APIs (REST, text commands), software update and bench instruments, all behind
replaceable, factory-selected implementations.

- Plan: [PLAN.md](PLAN.md)
- Architecture: [doc/arch.md](doc/arch.md)

Status: M0 (discovery). Everything target-specific is a dummy for now.

## Setup

```sh
python3 -m venv .venv && . .venv/bin/activate
pip install -e '.[dev]'
pytest && lint-imports && ruff check src tests
```

## Testing

The dummy device simulator is the regression bench: it runs everywhere, needs no hardware, and
every feature is tested against it end to end.

- **Prefer end-to-end and A/B tests over many unit tests.** A solo developer can't keep track
  of hundreds of small tests. A few scenario tests through the MCP tools catch more and stay
  readable.
- **A/B tests** run the same scenario on two variants and compare the outcomes: two firmware
  builds, REST vs. text commands, before vs. after an update.
- **Unit tests** only where logic is hard to reach end to end (factory selection, config
  validation, parsers).

```sh
pytest tests/integration    # end to end against the dummy device simulator
pytest --run-hardware       # also the tests that need the real bench
```

## Use

```sh
embedmcp targets                  # list targets from ./profiles (or --profiles DIR / $EMBEDMCP_PROFILES)
embedmcp describe dummy-device    # capabilities, chosen implementations or why none fits
embedmcp bench-status             # which bench resources are present
embedmcp registry                 # installed implementations
embedmcp serve                    # MCP server on stdio
```

## Connect an MCP client

`embedmcp serve` is an MCP server on stdio and works with any MCP client. Most clients take a
configuration like this; where it lives and the exact keys depend on the client:

```json
{
  "mcpServers": {
    "embedmcp": {
      "command": "/abs/path/to/EmbeddedMCP/.venv/bin/embedmcp",
      "args": ["serve"],
      "env": { "EMBEDMCP_PROFILES": "/abs/path/to/EmbeddedMCP/profiles" }
    }
  }
}
```
