"""Wrap CTF2's MCP tools as agent Tools for the ctf2 role.

The ctf2 role talks to the platform through the MCP server (Streamable HTTP + Bearer) —
whoami, next_challenges, start/get/delete environment, submit_flag, log_note, ... Each MCP
tool becomes one agent Tool whose parameters are the MCP tool's input schema, so the model
can discover the exact arguments. Business errors (McpError) are returned as text so the
model can react (e.g. recommend another token when the environment quota is full).
"""

import json
from typing import Any

from agent.loop import Tool
from backend.mcp_client import McpError, get_client


def _wrap(client, meta: dict) -> Tool:
    name = meta["name"]

    def handler(args: dict[str, Any], _client=client, _name=name) -> str:
        try:
            result = _client.call(_name, args or {})
            return json.dumps(result, ensure_ascii=False, indent=2)
        except McpError as e:
            return f"[平台错误] code={e.code} message={e.message}"

    return Tool(
        name=name,
        description=meta["description"],
        parameters=meta["input_schema"],
        handler=handler,
        repeat_key=lambda args, _n=name: (_n, json.dumps(args or {}, sort_keys=True)),
    )


def ctf2_tools(token: str) -> list[Tool]:
    """All CTF2 MCP tools for one agent token, dynamically wrapped from the server's schema."""
    client = get_client(token)
    return [_wrap(client, meta) for meta in client.list_tools()]
