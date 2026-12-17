# EmbeddedMCP

Generic MCP server and test library for embedded integration tests: build, flash, console,
device APIs (REST, text commands), software update and bench instruments, all behind
replaceable, factory-selected implementations.

- Plan: [PLAN.md](PLAN.md)
- Architecture: [doc/arch.md](doc/arch.md)

Status: skeleton (start of M0). Everything target-specific is a dummy for now.

```sh
python3 -m venv .venv && . .venv/bin/activate
pip install -e '.[dev]'
pytest
lint-imports
```
