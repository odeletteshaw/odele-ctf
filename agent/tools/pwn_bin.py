"""pwn category's docker-backed binary tools: run and send-input against an x86_64 Linux ELF.

The binary is compiled for x86_64 (see pwn/challenges/_common.py), which the arm64 host can't
execute directly — so every run goes through `docker run` in the Colima x86_64 VM. disassemble
stays host-side: the host's objdump can disassemble an x86_64 ELF.
"""

import subprocess
from pathlib import Path
from typing import Any

from agent.loop import Tool

RUNNER_IMAGE = "debian:bookworm-slim"  # glibc：平台 pwn 题的附件是 glibc 链接的 x86_64 ELF
BUILDER_IMAGE = "pwn-builder:latest"   # debian+gcc（glibc），见 pwn/challenges/_common.py
MAX_OUTPUT = 20_000


def _docker_run_ro(binary: Path, args: list[str], timeout: int = 60) -> str:
    """Run a read-only command against the binary inside the container and return its text."""
    proc = subprocess.run(
        ["docker", "run", "--rm", "-v", f"{binary.parent}:/work",
         "--platform", "linux/amd64", "-w", "/work", BUILDER_IMAGE, *args],
        capture_output=True, text=True, timeout=timeout,
    )
    out = proc.stdout
    if proc.stderr:
        out += ("\n" if out else "") + "[stderr]\n" + proc.stderr
    if len(out) > MAX_OUTPUT:
        out = out[:MAX_OUTPUT] + f"\n[truncated, {len(out)} chars]"
    return out


def disassemble_x64(binary: Path) -> str:
    """Symbol table (nm) + disassembly (GNU objdump -d), inside the container. The host's
    llvm-objdump renders symbols as `<_win>` and drops the disassembly under `-s`."""
    nm = _docker_run_ro(binary, ["nm", f"/work/{binary.name}"])
    objdump = _docker_run_ro(binary, ["objdump", "-d", f"/work/{binary.name}"])
    return "=== symbols (nm) ===\n" + nm + "\n\n=== disassembly (objdump -d) ===\n" + objdump


def disassemble_tool(binary: Path) -> Tool:
    return Tool(
        name="disassemble",
        description=(
            "Dump the target x86_64 binary: its symbol table (nm — find win()'s address and "
            "any useful function/gadget addresses) plus full disassembly (GNU objdump -d — find "
            "`ret` gadgets, which are `c3` bytes). Use the symbol table first to locate win()."
        ),
        parameters={"type": "object", "properties": {}},
        handler=lambda _args: disassemble_x64(binary),
    )


def run_x64(binary: Path, stdin: bytes = b"", env: dict[str, str] | None = None,
            timeout: int = 30) -> str:
    """Run the x86_64 binary in a container with the given raw stdin and extra env, and
    render stdout/stderr/exit code as text."""
    cmd = ["docker", "run", "--rm", "-i", "-v", f"{binary.parent}:/work",
           "--platform", "linux/amd64", "-w", "/work"]
    if env:
        for k, v in env.items():
            cmd += ["-e", f"{k}={v}"]
    cmd += [RUNNER_IMAGE, f"/work/{binary.name}"]
    try:
        proc = subprocess.run(cmd, input=stdin, capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return f"[timed out after {timeout}s]"
    out = proc.stdout.decode("utf-8", "replace")
    err = proc.stderr.decode("utf-8", "replace")
    text = out
    if err:
        text += ("\n" if text else "") + "[stderr]\n" + err
    if len(text) > MAX_OUTPUT:
        text = text[:MAX_OUTPUT] + f"\n[truncated, {len(text)} chars]"
    return f"[exit {proc.returncode}]\n{text}" if text.strip() else f"[exit {proc.returncode}, no output]"


def run_binary_tool(binary: Path, env: dict[str, str] | None = None) -> Tool:
    def handler(args: dict[str, Any]) -> str:
        stdin = str(args.get("stdin", "")).encode()
        return run_x64(binary, stdin=stdin, env=env)

    return Tool(
        name="run_binary",
        description=(
            "Run the target binary in the x86_64 sandbox and return its stdout/stderr/exit "
            "code. Pass 'stdin' (text) and/or 'args' (command-line arguments). Use it to see "
            "what the program prints for a given input."
        ),
        parameters={
            "type": "object",
            "properties": {
                "stdin": {"type": "string", "description": "Text fed to standard input."},
            },
        },
        handler=handler,
        repeat_key=lambda args: [str(args.get("stdin", ""))],
    )


def send_input_tool(binary: Path, env: dict[str, str] | None = None) -> Tool:
    def handler(args: dict[str, Any]) -> str:
        data = None
        if args.get("hex"):
            try:
                data = bytes.fromhex("".join(str(args["hex"]).split()))
            except ValueError as error:
                return f"Error: hex was not valid: {error}"
        else:
            data = str(args.get("text", "")).encode()
        if len(data) > 4096:
            return f"Error: payload too large ({len(data)} > 4096 bytes)."
        return run_x64(binary, stdin=data, env=env)

    return Tool(
        name="send_input",
        description=(
            "Deliver a payload to the target binary (in the x86_64 sandbox) and return its "
            "output. Provide the payload as 'hex' (hex-encoded bytes — best for packed "
            "addresses and NUL bytes) or as 'text'. Compute offsets/addresses with run_python, "
            "then send the hex."
        ),
        parameters={
            "type": "object",
            "properties": {
                "hex": {"type": "string", "description": "Hex-encoded payload bytes."},
                "text": {"type": "string", "description": "UTF-8 payload (alternative to hex)."},
            },
        },
        handler=handler,
        repeat_key=lambda args: [str(args.get("hex", "")), str(args.get("text", ""))],
    )


def nc_send_input_tool(host: str, port: int) -> Tool:
    """send_input that connects to a REMOTE pwn service (nc to host:port) instead of running
    the binary locally. Platform pwn challenges keep the flag in the remote service's
    environment; the attachment binary is only for offline analysis (disassemble)."""

    sock_state: dict[str, Any] = {"sock": None}

    def handler(args: dict[str, Any]) -> str:
        data = None
        if args.get("hex"):
            try:
                data = bytes.fromhex("".join(str(args["hex"]).split()))
            except ValueError as error:
                return f"Error: hex was not valid: {error}"
        else:
            data = str(args.get("text", "")).encode()
        if len(data) > 4096:
            return f"Error: payload too large ({len(data)} > 4096 bytes)."
        import socket
        import ssl
        sock = sock_state["sock"]
        banner = b""
        if sock is None:
            try:
                raw = socket.create_connection((host, port), timeout=15)
            except OSError as error:
                return f"Error: connect {host}:{port} failed: {error}"
            # tcp-ctf2:9999 is TLS-wrapped plaintext (the nc protocol runs after the TLS
            # handshake), self-signed certs expected.
            ctx = ssl.create_default_context()
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
            try:
                sock = ctx.wrap_socket(raw, server_hostname=host)
            except (ssl.SSLError, OSError) as error:
                raw.close()
                return f"Error: TLS handshake failed: {error}"
            sock_state["sock"] = sock
            # 首次：读服务端主动发的 banner（欢迎语/提示）。
            sock.settimeout(2)
            try:
                while True:
                    chunk = sock.recv(65536)
                    if not chunk:
                        break
                    banner += chunk
            except socket.timeout:
                pass
        # 投喂 payload（连接若已被对端关闭，忽略 send 的 EOF）。
        try:
            if data:
                sock.sendall(data)
        except (ssl.SSLEOFError, OSError):
            pass
        # 读输出。
        out = banner
        sock.settimeout(10)
        try:
            while True:
                try:
                    chunk = sock.recv(65536)
                except socket.timeout:
                    break
                if not chunk:
                    break
                out += chunk
                if len(out) > MAX_OUTPUT:
                    out += b"\n...[truncated]"
                    break
        except (ssl.SSLEOFError, OSError):
            pass
        return out.decode("utf-8", "replace") or "[no output]"

    return Tool(
        name="send_input",
        description=(
            "Send a payload to the REMOTE target service (nc to the challenge's TCP endpoint) "
            "and return its output. Provide the payload as 'hex' (hex-encoded bytes — best for "
            "packed addresses and NUL bytes) or 'text'. The flag lives in the remote service's "
            "environment, so exploit the remote service (not the local binary) to read it."
        ),
        parameters={
            "type": "object",
            "properties": {
                "hex": {"type": "string", "description": "Hex-encoded payload bytes."},
                "text": {"type": "string", "description": "UTF-8 payload (alternative to hex)."},
            },
        },
        handler=handler,
        repeat_key=lambda args: [str(args.get("hex", "")), str(args.get("text", ""))],
    )
