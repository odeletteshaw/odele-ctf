"""A thin sync wrapper over CTF2's MCP server (Streamable HTTP + Bearer token).

The controller is synchronous, but the MCP SDK is async. This keeps one persistent MCP
session alive in a background event-loop thread and exposes a blocking `call(tool, args)`
for the sync side. It replaces the hand-written REST calls in platform.py, so the platform's
tools, state and quotas (e.g. whoami's `max_environments`) are read through the standard
protocol instead of being re-implemented.

MCP URL: https://ctf2.dasctf.com/api/ai/v1/mcp
"""

import asyncio
import json
import threading
from typing import Any

from mcp import ClientSession
from mcp.client.session import CONNECTION_CLOSED
from mcp.shared.exceptions import MCPError as SDKError
from mcp.client.streamable_http import create_mcp_http_client, streamable_http_client

MCP_URL = "https://ctf2.dasctf.com/api/ai/v1/mcp"


class McpError(Exception):
    """The MCP tool answered isError=true (a platform business error)."""

    def __init__(self, code: str, message: str, extra: dict | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.extra = extra or {}


class _Connection:
    def __init__(self, token: str):
        self._token = token
        self._loop = asyncio.new_event_loop()
        self._stop = asyncio.Event()
        self._ready = threading.Event()
        self._failure = None
        self._thread = threading.Thread(target=self._run_loop, daemon=True)
        self._thread.start()
        if not self._ready.wait(timeout=60):
            self.close()
            raise RuntimeError("MCP 连接超时（60s 未就绪）")
        if self._failure is not None:
            raise RuntimeError("MCP 初始化失败") from self._failure

    def _run_loop(self):
        try:
            with asyncio.Runner(loop_factory=lambda: self._loop) as runner:
                runner.run(self._serve())
        except Exception as exc:
            self._failure = exc
        finally:
            self._ready.set()

    async def _serve(self):
        # AnyIO cancel scopes must exit in the task that entered them.
        headers = {"Authorization": f"Bearer {self._token}"}
        async with (
            create_mcp_http_client(headers=headers) as http,
            streamable_http_client(MCP_URL, http_client=http) as (read, write, *_),
            ClientSession(read, write) as session,
        ):
            self._session = session
            await session.initialize()
            self._ready.set()
            await self._stop.wait()

    # ---- sync interface -----------------------------------------------------
    def call(self, tool: str, args: dict[str, Any] | None = None) -> dict:
        """Call one MCP tool and return its JSON result. Raises McpError on isError."""
        fut = asyncio.run_coroutine_threadsafe(self._call_async(tool, args or {}), self._loop)
        return fut.result(timeout=120)

    def list_tools(self) -> list[dict]:
        """Return the MCP server's tools as [{name, description, input_schema}], for
        dynamically wrapping them into agent Tools."""
        fut = asyncio.run_coroutine_threadsafe(self._list_tools_async(), self._loop)
        return fut.result(timeout=60)

    async def _list_tools_async(self) -> list[dict]:
        result = await self._session.list_tools()
        return [{"name": t.name, "description": t.description or "",
                 "input_schema": t.input_schema or {}}
                for t in result.tools]

    async def _call_async(self, tool: str, args: dict[str, Any]) -> dict:
        result = await self._session.call_tool(tool, args or {})
        if result.is_error:
            # 平台业务错误：content 里是 {"code": ..., "message": ..., ...} 之类
            err = self._extract_error(result)
            raise McpError(err.get("code", "MCP_ERROR"),
                           err.get("message") or err.get("detail") or str(result.content),
                           err)
        for c in result.content:
            if hasattr(c, "text"):
                try:
                    return json.loads(c.text)
                except (json.JSONDecodeError, ValueError):
                    return {"text": c.text}
        return {}

    @staticmethod
    def _extract_error(result) -> dict:
        for c in result.content:
            if hasattr(c, "text"):
                try:
                    data = json.loads(c.text)
                    if isinstance(data, dict):
                        return data
                except (json.JSONDecodeError, ValueError):
                    pass
        return {}

    def close(self) -> None:
        try:
            self._loop.call_soon_threadsafe(self._stop.set)
        except RuntimeError:
            if not self._loop.is_closed():
                raise


class McpClient:
    def __init__(self, token: str):
        self._token = token
        self._lock = threading.Lock()
        self._connection = None

    def _request(self, operation, retry):
        for attempt in range(2):
            with self._lock:
                if self._connection is None or not self._connection._loop.is_running():
                    self._connection = _Connection(self._token)
                conn = self._connection
            try:
                return operation(conn)
            except SDKError as exc:
                if exc.code != CONNECTION_CLOSED:
                    raise
                with self._lock:
                    if self._connection is conn:
                        self._connection = None
                        conn.close()
                if attempt or not retry:
                    raise

    def call(self, tool: str, args: dict[str, Any] | None = None) -> dict:
        # A lost response does not mean a mutation failed.
        return self._request(lambda conn: conn.call(tool, args), retry=tool == "ctf2_agent_whoami")

    def list_tools(self) -> list[dict]:
        return self._request(lambda conn: conn.list_tools(), retry=True)

    def close(self):
        with self._lock:
            if self._connection is not None:
                self._connection.close()
                self._connection = None


_clients: dict[str, McpClient] = {}
_clients_lock = threading.Lock()


def get_client(token: str) -> McpClient:
    with _clients_lock:
        if token not in _clients:
            _clients[token] = McpClient(token)
        return _clients[token]
