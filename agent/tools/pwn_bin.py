"""pwn category's docker-backed binary tools: run and send-input against an x86_64 Linux ELF.

The binary is compiled for x86_64 (see pwn/challenges/_common.py), which the arm64 host can't
execute directly — so every run goes through `docker run` in the Colima x86_64 VM. disassemble
stays host-side: the host's objdump can disassemble an x86_64 ELF.
"""

import shutil
import subprocess
import threading
from pathlib import Path
from typing import Any

from agent.loop import Tool

RUNNER_IMAGE = "debian:bookworm-slim"  # glibc：平台 pwn 题的附件是 glibc 链接的 x86_64 ELF
BUILDER_IMAGE = "pwn-builder:latest"   # debian+gcc（glibc），见 pwn/challenges/_common.py
MAX_OUTPUT = 20_000


def _read_payload_file(file: str, workdir: Path | None) -> tuple[bytes | None, str | None]:
    """Read payload bytes from a file the model wrote via run_python (which shares `workdir`).

    Lets the model build the payload programmatically and hand it to send_input by name,
    instead of pasting a long hex literal (which LLMs mangle on long runs of one repeated
    byte — e.g. 'A'*140 -> '41'*280 degenerates into a runaway multi-KB literal).
    """
    path = Path(str(file))
    if workdir is not None and not path.is_absolute():
        path = workdir / path
    try:
        return path.read_bytes(), None
    except OSError as error:
        return None, f"Error: could not read payload file {path}: {error}"


def _escape_bytes(data: bytes) -> str:
    """Render raw socket bytes as an ASCII-safe, byte-recoverable string.

    Printable ASCII passes through; every other byte becomes the 4-char `\\xNN` escape.
    Unlike `utf-8` + `backslashreplace` (which collapses valid multi-byte UTF-8 sequences,
    e.g. 0xe8 0x86 0x83 -> '膃', silently losing bytes), this is lossless and unambiguous,
    so a leaked address can always be reassembled byte-for-byte.
    """
    parts: list[str] = []
    for b in data:
        if 0x20 <= b <= 0x7E and b != 0x5C:  # keep backslash out so '\x' is unambiguous
            parts.append(chr(b))
        else:
            parts.append(f"\\x{b:02x}")
    return "".join(parts)


def _docker_run_ro(binary: Path, args: list[str], timeout: int = 60) -> str:
    """Run a read-only command against the binary inside the container and return its text."""
    if not shutil.which("docker"):
        return "[docker not found: pwn 真二进制题需要 docker；请安装 Docker Desktop，或在 WSL2 / Linux 下运行]"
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
    if not shutil.which("docker"):
        return "[docker not found: pwn 真二进制题需要 docker；请安装 Docker Desktop，或在 WSL2 / Linux 下运行]"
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


def send_input_tool(binary: Path, env: dict[str, str] | None = None,
                    workdir: Path | None = None) -> Tool:
    def handler(args: dict[str, Any]) -> str:
        data = None
        if args.get("file"):
            data, err = _read_payload_file(args["file"], workdir)
            if err:
                return err
        elif args.get("hex"):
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
            "addresses and NUL bytes), as 'text', or as 'file' (a path to a payload file "
            "written by run_python in its working directory — PREFERRED for long payloads, "
            "since pasting a long hex literal can get mangled). Compute offsets/addresses "
            "with run_python, then send the hex."
        ),
        parameters={
            "type": "object",
            "properties": {
                "hex": {"type": "string", "description": "Hex-encoded payload bytes."},
                "text": {"type": "string", "description": "UTF-8 payload (alternative to hex)."},
                "file": {"type": "string", "description":
                    "Path to a payload file written by run_python (relative to its working "
                    "directory). Read as raw bytes — use this for long payloads instead of "
                    "pasting a long hex literal."},
            },
        },
        handler=handler,
        repeat_key=lambda args: [str(args.get("hex", "")), str(args.get("text", "")),
                                 str(args.get("file", ""))],
    )


def nc_send_input_tool(host: str, port: int, workdir: Path | None = None) -> Tool:
    """send_input that connects to a REMOTE pwn service (nc to host:port) instead of running
    the binary locally. Platform pwn challenges keep the flag in the remote service's
    environment; the attachment binary is only for offline analysis (disassemble)."""

    import socket
    import ssl

    sock_state: dict[str, Any] = {"conn": None}  # (sock, banner)
    lock = threading.Lock()  # 并发角色共用一个 socket 会互相污染/卡死，这里串行化 send_input

    def _connect() -> tuple[Any, bytes]:
        try:
            raw = socket.create_connection((host, port), timeout=15)
        except OSError as error:
            print(f"[nc] connect {host}:{port} FAILED: {error}", flush=True)
            raise RuntimeError(f"connect {host}:{port} failed: {error}")
        print(f"[nc] tcp connected {host}:{port}", flush=True)
        # tcp-ctf2:9999 is TLS-wrapped plaintext (the nc protocol runs after the TLS
        # handshake), self-signed certs expected.
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        try:
            sock = ctx.wrap_socket(raw, server_hostname=host)
        except (ssl.SSLError, OSError) as error:
            print(f"[nc] TLS handshake FAILED: {error}", flush=True)
            raw.close()
            raise RuntimeError(f"TLS handshake failed: {error}")
        print("[nc] TLS ok", flush=True)
        # 首次：读服务端主动发的 banner（欢迎语/提示）。
        sock.settimeout(2)
        banner = b""
        try:
            while True:
                chunk = sock.recv(65536)
                if not chunk:
                    break
                banner += chunk
        except socket.timeout:
            pass
        print(f"[nc] banner ({len(banner)}B): {banner[:200]!r}", flush=True)
        return sock, banner

    def _close_conn() -> None:
        conn = sock_state["conn"]
        if conn is not None:
            try:
                conn[0].close()
            except OSError:
                pass
        sock_state["conn"] = None

    def _handler(args: dict[str, Any]) -> str:
        data = None
        if args.get("file"):
            data, err = _read_payload_file(args["file"], workdir)
            if err:
                return err
        elif args.get("hex"):
            try:
                data = bytes.fromhex("".join(str(args["hex"]).split()))
            except ValueError as error:
                return f"Error: hex was not valid: {error}"
        else:
            data = str(args.get("text", "")).encode()
        if len(data) > 4096:
            return f"Error: payload too large ({len(data)} > 4096 bytes)."
        # wait_for：发送后先读到指定子串（recvuntil）再返回，用于「先送长度/阶段一，等提示
        # 再送下一步」的多步交互。子串按 UTF-8 文本匹配（如 "name?"、"$ "、"> "）。
        wait_for = None
        if args.get("wait_for"):
            wait_for = str(args["wait_for"]).encode()
        # 原样发送（send 语义，不自动补换行）：read() 定长读对多出来的换行很敏感，
        # 会自动覆盖 saved ebp 首字节等关键位置，污染泄漏/偏移。行式输入（gets/scanf）
        # 需要换行时，由调用方自己在 hex/text 里带上 0x0a。

        # 一次性 pwn 程序（读一次就退出）会让 socket EOF；复用旧 socket 时若发现对端已关
        # （发送失败或读到 EOF），重连再投喂一次，这样「先探测后利用」也能把真 payload 送到。
        for _attempt in range(2):
            conn = sock_state["conn"]
            sock, banner = conn if conn is not None else (None, b"")
            fresh = False  # 本次是否新建连接：banner 只在新建时展示一次，复用连接不再重复
            if sock is None:
                try:
                    sock, banner = _connect()
                except RuntimeError as error:
                    return f"Error: {error}"
                sock_state["conn"] = (sock, banner)
                fresh = True
            send_ok = True
            try:
                if data:
                    sock.sendall(data)
            except (ssl.SSLEOFError, OSError):
                send_ok = False
            print(f"[nc] send {len(data)}B ok={send_ok}", flush=True)
            if not send_ok:
                _close_conn()  # 旧连接已死，重连再投喂
                continue
            # banner 只在本次新建连接时展示一次；复用旧连接时输出里不再重复出现，
            # 否则每次输出都带 "Do you know repeater?" 会误导 agent 以为每轮都重连了。
            out = banner if fresh else b""
            new = b""  # 本次调用新收到的字节；wait_for 只在新数据里匹配，避免被 banner 误命中
            sock.settimeout(5 if wait_for is not None else 10)
            eof = False
            try:
                while True:
                    try:
                        chunk = sock.recv(65536)
                    except socket.timeout:
                        print(f"[nc] recv timeout, got {len(out)}B so far", flush=True)
                        break
                    if not chunk:
                        eof = True
                        print(f"[nc] recv EOF, got {len(out)}B", flush=True)
                        break
                    new += chunk
                    out += chunk
                    if wait_for is not None and wait_for in new:
                        break  # 命中提示子串：程序通常已阻塞等下一步输入，立即返回
                    if len(out) > MAX_OUTPUT:
                        out += b"\n...[truncated]"
                        break
            except (ssl.SSLEOFError, OSError):
                eof = True
                print(f"[nc] recv error, got {len(out)}B", flush=True)
            print(f"[nc] out ({len(out)}B): {out[:200]!r}", flush=True)
            if eof:
                _close_conn()  # 对端退出，下次调用重连
            # 非可打印字节（如泄漏的 libc 地址）用 \xNN 转义保留，可打印 ASCII 原样；
            # 这样字节无损、agent 能逐字节反解回地址。别用 utf-8+backslashreplace：合法的
            # 多字节 UTF-8 序列（0xe8 0x86 0x83）会被折叠成一个 Unicode 字符，字节丢了。
            return _escape_bytes(out) or "[no output]"
        return "[no output]"

    def handler(args: dict[str, Any]) -> str:
        with lock:
            return _handler(args)

    return Tool(
        name="send_input",
        description=(
            "Send a payload to the REMOTE target service (nc to the challenge's TCP endpoint) "
            "and return its output. Provide the payload as 'hex' (hex-encoded bytes — best for "
            "packed addresses and NUL bytes), 'text', or 'file' (a path to a payload file "
            "written by run_python — PREFERRED for long payloads, because pasting a long hex "
            "literal with a long run of one repeated byte (e.g. 'A'*140) can get mangled into a "
            "runaway multi-KB literal). The payload is sent AS-IS (no implicit "
            "newline): for fixed-size read() you must send the exact byte count, and for "
            "line-based input (gets/fgets/scanf) you must include a trailing 0x0a yourself. "
            "The flag lives in the remote service's environment, so exploit the remote service "
            "(not the local binary) to read it. Each call reconnects if the service already "
            "exited after the previous input (one-shot binaries). "
            "Raw output bytes that are NOT printable ASCII (e.g. a leaked libc address) are "
            "shown as \\xNN escapes, while printable ASCII passes through — reassemble the "
            "\\xNN back to bytes to recover the exact address. "
            "The connection PERSISTS across calls, so a multi-step interaction (e.g. scanf for a "
            "length, then read() of that many bytes, then a spawned shell reading a command) "
            "must NOT be sent as one blob: one blob lets scanf's buffered stdio read ahead and "
            "steal the bytes meant for the later raw read()/shell, so the program hangs or "
            "crashes. Split it into steps — first send_input the length with wait_for set to the "
            "next prompt (e.g. wait_for='name?'), THEN send_input the payload; a shell command "
            "appended after the payload is read by the spawned shell once read() has consumed "
            "the overflow bytes."
        ),
        parameters={
            "type": "object",
            "properties": {
                "hex": {"type": "string", "description": "Hex-encoded payload bytes."},
                "text": {"type": "string", "description": "UTF-8 payload (alternative to hex)."},
                "file": {"type": "string", "description":
                    "Path to a payload file written by run_python (relative to its working "
                    "directory). Read as raw bytes — use this for long payloads instead of "
                    "pasting a long hex literal."},
                "wait_for": {"type": "string", "description":
                    "Optional UTF-8 prompt substring. After sending, read until this substring "
                    "appears in the NEW output, then return immediately (recvuntil semantics). "
                    "Use it to synchronize a multi-step exchange — e.g. wait_for='name?' after "
                    "sending a scanf length, before sending the overflow payload."},
            },
        },
        handler=handler,
        repeat_key=lambda args: [str(args.get("hex", "")), str(args.get("text", "")),
                                 str(args.get("file", "")), str(args.get("wait_for", ""))],
    )
