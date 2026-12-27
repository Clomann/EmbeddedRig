"""The control panel: configuration, tool forms, console, journal and leases of one server.

    embeddedrig serve --transport streamable-http          # on the lab host
    embeddedrig-panel --url http://127.0.0.1:8000/mcp      # anywhere that reaches it

Observing (profiles, console, journal, leases) reads the server's resources and takes no lease.
Running a tool acts like any other client of the server: the first operation on a target
leases it for the server.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import time
from pathlib import Path
from typing import Any, ClassVar

import yaml
from rich.syntax import Syntax
from rich.text import Text
from textual import on, work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.widgets import (
    Button,
    Checkbox,
    DataTable,
    Footer,
    Header,
    Input,
    Label,
    ProgressBar,
    RichLog,
    Select,
    Static,
    TabbedContent,
    TabPane,
    Tree,
)

from embeddedrig_panel.client import PanelClient, ToolInfo
from embeddedrig_panel.schema import Field, fields, parse

DEFAULT_URL = "http://127.0.0.1:8000/mcp"
_SECTIONS = ("targets", "benches", "boards", "apis")


def _yaml(data: Any) -> Syntax:
    return Syntax(yaml.safe_dump(data, sort_keys=False, allow_unicode=True), "yaml", word_wrap=True)


class Panel(App[None]):
    TITLE = "EmbeddedRig"
    CSS = """
    #nav { width: 34; border-right: solid $panel; }
    .pane-title { text-style: bold; padding: 0 1; background: $panel; }
    #config > VerticalScroll { width: 1fr; }
    #run-left { width: 50; border-right: solid $panel; }
    #form { height: 1fr; }
    #form Input, #form Select { margin-bottom: 1; }
    #tool-help { color: $text-muted; padding: 0 1 1 1; }
    #run-bar { height: auto; padding: 0 1; }
    #run-bar Button { margin-right: 2; }
    #progress-text { padding: 0 1; color: $text-muted; height: 1; }
    #console-bar { height: auto; }
    #console-input { width: 1fr; }
    """
    BINDINGS: ClassVar = [
        Binding("ctrl+r", "run_tool", "Run tool"),
        Binding("f5", "reload", "Reload"),
        Binding("q", "quit", "Quit"),
    ]

    def __init__(self, url: str | Any = DEFAULT_URL, profiles: Path | None = None) -> None:
        super().__init__()
        self.url = url
        self.profiles_dir = profiles
        self.client: PanelClient | None = None
        self.tools: dict[str, ToolInfo] = {}
        self.profiles: dict[str, Any] = {}
        self.target: str | None = None
        self.form_fields: list[Field] = []
        self.console_cursor: int | None = None
        self.console_target: str | None = None
        self.journal_cursor: int | None = None
        self.connected = asyncio.Event()

    # -- layout ------------------------------------------------------------------------
    def compose(self) -> ComposeResult:
        yield Header()
        with Horizontal():
            yield Tree("profiles", id="nav")
            with TabbedContent(id="tabs"):
                with TabPane("Config", id="tab-config"), Horizontal(id="config"):
                    with VerticalScroll():
                        yield Label("Resolved (from the server)", classes="pane-title")
                        yield Static(id="resolved")
                    with VerticalScroll():
                        yield Label("File (local profiles)", classes="pane-title")
                        yield Static(id="raw")
                with TabPane("Run", id="tab-run"), Horizontal():
                    with Vertical(id="run-left"):
                        yield Select[str]([], prompt="tool", id="tool")
                        yield Static(id="tool-help")
                        yield VerticalScroll(id="form")
                        with Horizontal(id="run-bar"):
                            yield Button("Run", id="run", variant="primary")
                            yield Button("Clear", id="clear-output")
                    with Vertical():
                        yield ProgressBar(id="progress", show_eta=False)
                        yield Static(id="progress-text")
                        yield RichLog(id="output", wrap=True, markup=False, highlight=True)
                with TabPane("Console", id="tab-console"), Vertical():
                    yield RichLog(id="console", wrap=True, markup=False)
                    with Horizontal(id="console-bar"):
                        yield Input(placeholder="send a line (console_send)", id="console-input")
                        yield Button("Open console", id="console-open")
                with TabPane("Journal", id="tab-journal"):
                    yield DataTable(id="journal", cursor_type="row", zebra_stripes=True)
                with TabPane("Leases", id="tab-leases"):
                    yield DataTable(id="leases", cursor_type="row")
        yield Footer()

    def on_mount(self) -> None:
        self.sub_title = str(self.url)
        self.query_one("#journal", DataTable).add_columns("time", "holder", "op", "target", "", "s", "summary")
        self.query_one("#leases", DataTable).add_columns("lease", "holder", "pid", "since", "here", "idle s")
        self.connect()
        self.set_interval(0.5, self.poll_console)
        self.set_interval(2.0, self.poll_journal)
        self.set_interval(2.0, self.poll_leases)

    # -- connection --------------------------------------------------------------------
    @work(exclusive=True, group="connection")
    async def connect(self) -> None:
        """Own the session for the app's lifetime (it must be closed by the task that opened it)."""
        try:
            async with PanelClient(self.url) as client:
                self.client = client
                await self.load()
                self.connected.set()
                await asyncio.Event().wait()
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - shown to the user
            self.client = None
            self.notify(f"cannot reach {self.url}: {exc}", severity="error", timeout=15)

    async def load(self) -> None:
        assert self.client is not None
        self.tools = {t.name: t for t in await self.client.tools()}
        options = [(f"{n}{'' if t.read_only else '  *'}", n) for n, t in self.tools.items()]
        self.query_one("#tool", Select).set_options(options)
        result = await self.client.resource("embeddedrig://profiles")
        self.profiles = result.get("data") or {}
        self.build_tree()
        if not result.get("ok"):
            self.notify(result.get("summary", "profiles not readable"), severity="error")

    def action_reload(self) -> None:
        if self.client is not None:
            self.run_worker(self.load(), group="load", exclusive=True)

    # -- configuration -----------------------------------------------------------------
    def build_tree(self) -> None:
        tree = self.query_one("#nav", Tree)
        tree.clear()
        tree.root.set_label(", ".join(Path(root).name for root in self.profiles.get("roots", [])) or "profiles")
        tree.root.expand()
        for section in _SECTIONS:
            items = self.profiles.get(section, {})
            node = tree.root.add(f"{section} ({len(items)})", data=(section, None), expand=True)
            for name in items:
                node.add_leaf(name, data=(section, name))
        problems = self.profiles.get("errors", []) + self.profiles.get("warnings", [])
        for target, items in self.profiles.get("target_problems", {}).items():
            problems += [f"{target}: {p}" for p in items]
        tree.root.add_leaf(Text(f"problems ({len(problems)})", style="red" if problems else ""), data=("problems", None))
        targets = list(self.profiles.get("targets", {}))
        if targets and self.target not in targets:
            self.select_target(targets[0])
        self.show_config("targets", self.target)

    @on(Tree.NodeSelected, "#nav")
    def node_selected(self, event: Tree.NodeSelected) -> None:
        section, name = event.node.data or (None, None)
        if section == "targets" and name:
            self.select_target(name)
        self.show_config(section, name)

    def select_target(self, name: str) -> None:
        self.target = name
        self.sub_title = f"{self.url}  ·  target {name}"
        try:
            target_input = self.query_one("#arg-target", Input)
        except Exception:  # noqa: BLE001 - no form with a target field
            return
        target_input.value = name

    def show_config(self, section: str | None, name: str | None) -> None:
        resolved, raw = self.query_one("#resolved", Static), self.query_one("#raw", Static)
        if section == "problems":
            problems = {
                "errors": self.profiles.get("errors", []),
                "warnings": self.profiles.get("warnings", []),
                "target_problems": self.profiles.get("target_problems", {}),
            }
            resolved.update(_yaml(problems))
            raw.update("")
            return
        entry = self.profiles.get(section or "", {}).get(name or "")
        if entry is None:
            resolved.update(Text("Select a profile on the left.", style="dim"))
            raw.update("")
            return
        resolved.update(_yaml(entry["profile"]))
        raw.update(self.raw_file(entry.get("source")))

    def raw_file(self, source: str | None) -> Syntax | Text:
        if not source:
            return Text("no source file", style="dim")
        roots = [self.profiles_dir] if self.profiles_dir else []
        roots += [Path(root) for root in self.profiles.get("roots", [])]
        for root in roots:
            path = root / source
            if path.is_file():
                return Syntax(path.read_text(), "yaml", line_numbers=True, word_wrap=True)
        return Text(f"{source}: not found locally (server profiles: {', '.join(self.profiles.get('roots', []))})", style="dim")

    # -- running tools -----------------------------------------------------------------
    @on(Select.Changed, "#tool")
    async def tool_changed(self, event: Select.Changed) -> None:
        form = self.query_one("#form", VerticalScroll)
        await form.remove_children()
        tool = self.tools.get(str(event.value)) if event.value is not Select.BLANK else None
        self.form_fields = fields(tool.schema) if tool else []
        changes = "" if tool is None or tool.read_only else "* acts on the bench (takes the target's lease)\n\n"
        self.query_one("#tool-help", Static).update(changes + (tool.description if tool else ""))
        widgets = []
        for f in self.form_fields:
            label = f"{f.name}{' *' if f.required else ''}  ({f.kind})"
            if f.kind == "boolean":
                widgets.append(Checkbox(f.name, value=bool(f.default), id=f"arg-{f.name}"))
                continue
            widgets.append(Label(label))
            if f.kind == "enum":
                widgets.append(
                    Select[Any](
                        [(str(c), c) for c in f.choices],
                        value=f.default if f.default in f.choices else Select.BLANK,
                        allow_blank=not f.required,
                        id=f"arg-{f.name}",
                    )
                )
                continue
            value = self.target if f.name == "target" and self.target else ""
            if not value and f.default is not None:
                value = f.default if isinstance(f.default, str) else json.dumps(f.default)
            widgets.append(Input(value=value, placeholder=f.description or f.kind, id=f"arg-{f.name}"))
        await form.mount_all(widgets)

    def collect_args(self) -> dict[str, Any]:
        args: dict[str, Any] = {}
        for f in self.form_fields:
            widget = self.query_one(f"#arg-{f.name}")
            if isinstance(widget, Checkbox):
                if widget.value != bool(f.default) or f.required:
                    args[f.name] = widget.value
            elif isinstance(widget, Select):
                if widget.value is not Select.BLANK:
                    args[f.name] = widget.value
            elif isinstance(widget, Input) and widget.value.strip():
                args[f.name] = parse(f, widget.value)
            if f.required and f.name not in args:
                raise ValueError(f"{f.name} is required")
        return args

    @on(Button.Pressed, "#run")
    def action_run_tool(self) -> None:
        name = self.query_one("#tool", Select).value
        if name is Select.BLANK or self.client is None:
            self.notify("pick a tool first" if self.client else "not connected", severity="warning")
            return
        try:
            args = self.collect_args()
        except ValueError as exc:
            self.notify(str(exc), severity="error")
            return
        self.run_tool(str(name), args)

    @work(group="tools")
    async def run_tool(self, name: str, args: dict[str, Any]) -> dict[str, Any] | None:
        assert self.client is not None
        output = self.query_one("#output", RichLog)
        bar, text = self.query_one("#progress", ProgressBar), self.query_one("#progress-text", Static)
        bar.update(total=None, progress=0)
        text.update(f"{name} running…")
        output.write(Text(f"▶ {name} {json.dumps(args)}", style="bold"))

        async def progress(value: float, total: float | None, message: str | None) -> None:
            bar.update(total=total, progress=value)
            text.update(message or f"{name}: {value:g}")

        started = time.monotonic()
        try:
            result = await self.client.call(name, args, progress)
        except Exception as exc:  # noqa: BLE001 - shown to the user
            result = {"ok": False, "summary": f"{type(exc).__name__}: {exc}", "data": None}
        elapsed = time.monotonic() - started
        bar.update(total=1, progress=1)
        text.update(f"{name}: {'ok' if result.get('ok') else 'failed'} in {elapsed:.1f} s")
        self.write_result(output, result)
        return result

    def write_result(self, output: RichLog, result: dict[str, Any]) -> None:
        ok = result.get("ok")
        output.write(Text(("✔ " if ok else "✘ ") + str(result.get("summary", "")), style="green" if ok else "red"))
        for w in result.get("warnings") or []:
            output.write(Text(f"  warning: {w}", style="yellow"))
        for a in result.get("artifacts") or []:
            output.write(Text(f"  artifact: {a.get('name')}: {a.get('uri')}", style="cyan"))
        error = result.get("error")
        if error:
            output.write(_yaml(error))
        if result.get("data") is not None:
            output.write(_yaml(result["data"]))
        output.write("")

    @on(Button.Pressed, "#clear-output")
    def clear_output(self) -> None:
        self.query_one("#output", RichLog).clear()

    # -- live views --------------------------------------------------------------------
    async def poll(self, uri: str) -> dict[str, Any] | None:
        """The data of a resource. None without an answer (the next tick tries again), or when the
        panel was closed meanwhile: its widgets are gone then."""
        if self.client is None or not self.is_running:
            return None
        try:
            result = await self.client.resource(uri)
        except Exception:  # noqa: BLE001 - try again next tick
            return None
        return (result.get("data") or {}) if self.is_running else None

    # -- console -----------------------------------------------------------------------
    async def poll_console(self) -> None:
        if self.client is None or self.target is None or not self.is_running:
            return
        if self.console_target != self.target:
            self.console_target, self.console_cursor = self.target, None
            self.query_one("#console", RichLog).clear()
        since = "" if self.console_cursor is None else f"?since={self.console_cursor}"
        data = await self.poll(f"embeddedrig://{self.target}/console{since}")
        if data is None:
            return
        self.query_one("#console-open", Button).display = not data.get("open")
        if not data.get("open"):
            self.console_cursor = None
            return
        if data.get("text"):
            self.query_one("#console", RichLog).write(data["text"].rstrip("\n"))
        self.console_cursor = data.get("end")

    @on(Button.Pressed, "#console-open")
    def open_console(self) -> None:
        if self.target:
            self.run_tool("console_read", {"target": self.target})

    @on(Input.Submitted, "#console-input")
    def console_send(self, event: Input.Submitted) -> None:
        if self.target and event.value:
            self.run_tool("console_send", {"target": self.target, "data": event.value})
            event.input.value = ""

    # -- journal and leases ------------------------------------------------------------
    async def poll_journal(self) -> None:
        since = "" if self.journal_cursor is None else f"?since={self.journal_cursor}"
        data = await self.poll(f"embeddedrig://journal{since}")
        if data is None:
            return
        table = self.query_one("#journal", DataTable)
        if data.get("reset"):
            table.clear()
        for e in data.get("entries", []):
            table.add_row(
                time.strftime("%H:%M:%S", time.localtime(e.get("time", 0))),
                e.get("holder", ""),
                e.get("op", ""),
                e.get("target", ""),
                Text("ok", style="green") if e.get("ok") else Text(e.get("error") or "fail", style="red"),
                f"{e.get('duration_s', 0):.2f}",
                e.get("summary", ""),
            )
        if data.get("entries"):
            table.move_cursor(row=table.row_count - 1)
        self.journal_cursor = data.get("end", self.journal_cursor)

    async def poll_leases(self) -> None:
        data = await self.poll("embeddedrig://leases")
        if data is None:
            return
        table = self.query_one("#leases", DataTable)
        table.clear()
        rows = [(f"target:{k}", v) for k, v in data.get("targets", {}).items()]
        rows += [(f"resource:{k}", v) for k, v in data.get("resources", {}).items()]
        for key, info in rows:
            if info is None:
                table.add_row(key, Text("free", style="dim"), "", "", "", "")
                continue
            since = time.strftime("%H:%M:%S", time.localtime(info.get("since", 0)))
            table.add_row(
                key,
                info.get("holder", "?"),
                str(info.get("pid", "")),
                since,
                "yes" if info.get("held_here") else "no",
                str(info.get("idle_s", "")),
            )


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="embeddedrig-panel", description="Control panel for an EmbeddedRig server")
    p.add_argument("--url", default=os.environ.get("EMBEDDEDRIG_URL", DEFAULT_URL), help=f"default: {DEFAULT_URL}")
    p.add_argument(
        "--profiles",
        type=Path,
        default=os.environ.get("EMBEDDEDRIG_PROFILES"),
        help="local profiles directory for the file view (default: the server's, if reachable)",
    )
    args = p.parse_args(argv)
    Panel(args.url, args.profiles).run()


if __name__ == "__main__":
    main()
