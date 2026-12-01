"""tcp_request — raw TCP/TLS interaction for endpoints http_request can't handle.

Some CTF2 targets expose a TCP-mode endpoint (tcp-ctf2:9999) that is not HTTP: it speaks
TLS but replies with a raw banner (e.g. an ASCII-art "TARGET NOT FOUND") instead of an
HTTP response line. httpx chokes on that ("no response line received"), so this tool talks
raw sockets: connect (TLS if the URL is https://), read any banner the server sends first,
optionally send raw bytes, then read the rest of the response.
"""

import base64
import re
import socket
import ssl
from typing import Any

import httpx

from agent.loop import Tool

MAX_RESPONSE_BYTES = 60_000

_ANSI = re.compile(r"\x1b\[[0-9;]*m")


def _strip_ansi(text: str) -> str:
    return _ANSI.sub("", text)


def _is_target_gone(text: str) -> bool:
    return "target not found" in text.lower()


def _collect(sock: socket.socket, timeout: float, budget: int) -> bytes:
    """Read until the server closes or the socket times out, keeping the head and tail of
    an oversized response (status text often sits after a big ASCII-art banner)."""
    collected = b""
    sock.settimeout(timeout)
    try:
        while True:
            chunk = sock.recv(65536)
            if not chunk:
                break
            collected += chunk
            if len(collected) > budget:
                half = budget // 2
                collected = collected[:half] + b"\n...[truncated middle]...\n" + collected[-half:]
                break
    except (socket.timeout, OSError):
        pass
    return collected


def run_tcp(target: str, data: bytes | None, recv_timeout: float) -> str:
    url = httpx.URL(target)
    host = url.host
    port = url.port or (443 if url.scheme == "https" else 80)
    use_tls = url.scheme == "https"
    try:
        raw = socket.create_connection((host, port), timeout=10)
    except OSError as error:
        return f"Error: connect {host}:{port} failed: {error}"
    sock = raw
    if use_tls:
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        try:
            sock = ctx.wrap_socket(raw, server_hostname=host)
        except (ssl.SSLError, OSError) as error:
            raw.close()
            return f"Error: TLS handshake with {host}:{port} failed: {error}"
    # 先读服务端主动发送的 banner（短超时），再发送数据、再读剩余响应。
    collected = _collect(sock, min(recv_timeout, 2.0), MAX_RESPONSE_BYTES)
    if data:
        try:
            sock.sendall(data)
        except OSError as error:
            sock.close()
            return f"Error: send failed: {error}"
    collected += _collect(sock, recv_timeout, MAX_RESPONSE_BYTES)
    sock.close()
    if not collected:
        return "[no response]"
    text = _strip_ansi(collected.decode("utf-8", "replace"))
    if _is_target_gone(text):
        text += (
            "\n\n[注意] 响应里出现 'target not found'：这个容器实例已经失效/不在运行。"
            "不要继续在这上面试 payload——先重新启动环境（或请用户重开题目），再重连。"
        )
    return text


def tcp_tool(targets: list[str]) -> Tool:
    def handler(args: dict[str, Any]) -> str:
        idx = args.get("target", 0)
        if isinstance(idx, bool) or not isinstance(idx, int) or not (0 <= idx < len(targets)):
            return f"Error: target index {idx!r} out of range 0..{len(targets)-1}"
        data = None
        if args.get("data_b64"):
            try:
                data = base64.b64decode(str(args["data_b64"]))
            except Exception:
                return "Error: data_b64 is not valid base64"
        timeout = float(args.get("recv_timeout", 3.0))
        return run_tcp(targets[idx], data, timeout)

    return Tool(
        name="tcp_request",
        description=(
            "Open a raw TCP connection to a target (TLS if its URL is https://), read any "
            "banner the server sends first, optionally send raw bytes, and return the raw "
            "response as text (ANSI stripped). Use it for endpoints http_request can't handle, "
            "e.g. a TCP-mode port that replies with a banner instead of an HTTP response line. "
            "'target' selects the URL (0-based); 'data_b64' is the optional raw payload to "
            "send, base64-encoded; omit data_b64 to just read the banner."
        ),
        parameters={
            "type": "object",
            "properties": {
                "target": {"type": "integer", "description": "0-based target index; omit for the first"},
                "data_b64": {"type": "string", "description": "Raw bytes to send, base64-encoded; omit to just read the banner"},
                "recv_timeout": {"type": "number", "description": "Seconds to wait for response (default 3)"},
            },
        },
        handler=handler,
        repeat_key=lambda args: [str(args.get("target", 0)), str(args.get("data_b64", ""))],
    )
