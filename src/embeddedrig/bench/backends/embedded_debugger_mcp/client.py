"""A synchronous MCP client of a server that runs as a child process over stdio.

The MCP SDK's client is async and the backends are sync, so the client runs on an event loop in
a thread of its own. One task there opens the session (it starts the child and does the
initialize handshake) and closes it again; each ``call`` runs as a task beside it while the
caller's thread waits for the result. The child's stderr goes to a file.
"""

from __future__ import annotations

import asyncio
import os
import threading
from collections.abc import Coroutine
from concurrent.futures import TimeoutError as FutureTimeout
from pathlib import Path
from typing import IO, Any

from embeddedrig.core.errors import OperationTimeout, ToolFailed

_CLOSE_S = 10.0


class StdioMcpClient:
    def __init__(
        self, command: str, args: list[str], *, cwd: Path, stderr: Path, timeout: float, name: str
    ) -> None:
        """Start ``command`` and connect; raise ``ToolFailed`` (with its stderr's tail) if it
        doesn't come up within ``timeout`` seconds."""
        self.name, self.stderr_path = name, stderr
        self._errlog: IO[str] = open(stderr, "w")  # noqa: SIM115 - the child writes to it until close
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._loop.run_forever, daemon=True, name=f"{name}-mcp")
        self._thread.start()
        self._client: Any = None
        self._runner: asyncio.Task[None] | None = None
        self._stop: asyncio.Event | None = None
        self._closed = False
        try:
            self._wait(self._open(command, args, cwd), timeout, "start")
        except BaseException:
            self.close()
            raise

    async def _open(self, command: str, args: list[str], cwd: Path) -> None:
        ready: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        self._stop = asyncio.Event()
        self._runner = asyncio.create_task(self._run(command, args, cwd, ready))
        await ready

    async def _run(self, command: str, args: list[str], cwd: Path, ready: asyncio.Future[None]) -> None:
        from mcp import Client
        from mcp.client.stdio import StdioServerParameters, stdio_client

        params = StdioServerParameters(command=command, args=args, cwd=cwd, env=dict(os.environ))
        try:
            # legacy: the initialize handshake (rmcp speaks 2024-11-05 and knows no server/discover)
            async with Client(stdio_client(params, errlog=self._errlog), mode="legacy", cache=None) as client:
                self._client = client
                ready.set_result(None)
                assert self._stop is not None
                await self._stop.wait()
        except BaseException as exc:  # noqa: BLE001 - reported to whoever waits for it
            if not ready.done():
                ready.set_exception(exc)
        finally:
            self._client = None

    def call(self, tool: str, arguments: dict[str, Any], timeout: float) -> str:
        """Run ``tool`` and return its text. A refusal (a JSON-RPC error, or a result marked as
        an error) raises ``ToolFailed`` with the server's message; so does a child that ended."""
        from mcp.shared.exceptions import ConnectionClosedError, MCPError, RequestTimeoutError

        client = self._client
        if client is None:
            raise ToolFailed(f"{self.name} is not running", tool=tool, stderr=self.stderr_tail())
        try:
            result = self._wait(client.call_tool(tool, arguments, read_timeout_seconds=timeout), timeout + 2, tool)
        except RequestTimeoutError as exc:
            raise OperationTimeout(f"{self.name} {tool} timed out after {timeout:g} s", tool=tool) from exc
        except ConnectionClosedError as exc:
            raise ToolFailed(f"{self.name} ended during {tool}: {exc}", tool=tool, stderr=self.stderr_tail()) from exc
        except MCPError as exc:
            raise ToolFailed(f"{self.name} {tool}: {exc.message}", tool=tool, code=exc.code) from exc
        text = "\n".join(getattr(c, "text", "") for c in result.content)
        if result.is_error:
            raise ToolFailed(f"{self.name} {tool}: {text}", tool=tool)
        return text

    def _wait(self, coro: Coroutine[Any, Any, Any], timeout: float, what: str) -> Any:
        future = asyncio.run_coroutine_threadsafe(coro, self._loop)
        try:
            return future.result(timeout)
        except FutureTimeout as exc:
            future.cancel()
            raise OperationTimeout(
                f"{self.name}: no answer to {what} within {timeout:g} s", stderr=self.stderr_tail()
            ) from exc
        except (ToolFailed, OperationTimeout):
            raise
        except Exception as exc:
            if what != "start":
                raise
            raise ToolFailed(
                f"{self.name} did not start: {_message(exc)}", stderr=self.stderr_tail(),
                hint=f"see {self.stderr_path}",
            ) from exc

    def stderr_tail(self, lines: int = 15) -> str:
        try:
            return "\n".join(self.stderr_path.read_text(errors="replace").strip().splitlines()[-lines:])
        except OSError:
            return ""

    def close(self) -> None:
        """End the session and the child (stdin closes; it exits, or is terminated)."""
        if self._closed:
            return
        self._closed = True

        async def shutdown() -> None:
            if self._stop is not None:
                self._stop.set()
            if self._runner is not None:
                await asyncio.wait_for(self._runner, _CLOSE_S)

        try:
            asyncio.run_coroutine_threadsafe(shutdown(), self._loop).result(_CLOSE_S + 1)
        except Exception:  # noqa: BLE001, S110 - closing anyway
            pass
        finally:
            self._loop.call_soon_threadsafe(self._loop.stop)
            self._thread.join(_CLOSE_S)
            if not self._thread.is_alive():
                self._loop.close()
            self._errlog.close()


def _message(exc: BaseException) -> str:
    """The first leaf of an exception group, else the exception itself."""
    while isinstance(exc, BaseExceptionGroup) and exc.exceptions:
        exc = exc.exceptions[0]
    return f"{type(exc).__name__}: {exc}" if str(exc) else type(exc).__name__
