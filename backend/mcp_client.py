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

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

MCP_URL = "https://ctf2.dasctf.com/api/ai/v1/mcp"


class McpError(Exception):
    """The MCP tool answered isError=true (a platform business error)."""

    def __init__(self, code: str, message: str, extra: dict | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.extra = extra or {}


class McpClient:
    def __init__(self, token: str):
        self._token = token
        self._loop = asyncio.new_event_loop()
        self._session: ClientSession | None = None
        self._http: httpx.AsyncClient | None = None
        self._ctx = None
        self._ready = threading.Event()
        self._thread = threading.Thread(target=self._run_loop, daemon=True)
        self._thread.start()
        if not self._ready.wait(timeout=60):
            raise RuntimeError("MCP 连接超时（60s 未就绪）")

    # ---- background event loop ---------------------------------------------
    def _run_loop(self) -> None:
        asyncio.set_event_loop(self._loop)
        self._loop.run_until_complete(self._connect())
        self._loop.run_forever()

    async def _connect(self) -> None:
        self._http = httpx.AsyncClient(headers={"Authorization": f"Bearer {self._token}"})
        self._ctx = streamable_http_client(MCP_URL, http_client=self._http)
        read, write = await self._ctx.__aenter__()
        self._session = ClientSession(read, write)
        await self._session.__aenter__()  # 启动 session 的 dispatcher（否则 send_request 报 "before run"）
        await self._session.initialize()
        self._ready.set()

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
        def _close() -> None:
            if self._ctx is not None:
                self._loop.create_task(self._ctx.__aexit__(None, None, None))
            self._loop.stop()

        if self._loop.is_running():
            self._loop.call_soon_threadsafe(_close)


_clients: dict[str, "McpClient"] = {}


def get_client(token: str) -> "McpClient":
    """Reuse one persistent MCP session per token (connecting is a few seconds; the
    controller creates PlatformClient objects frequently, so don't reconnect each time)."""
    client = _clients.get(token)
    if client is None:
        client = McpClient(token)
        _clients[token] = client
    return client
