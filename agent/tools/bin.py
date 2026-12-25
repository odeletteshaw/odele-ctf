"""The reverse category's agent capabilities: disassemble a binary and run it sandboxed."""

import subprocess
import sys
from pathlib import Path

from agent.loop import Tool
from agent.sandbox import run_command

MAX_DISASM_CHARS = 60_000


def _disassemble(binary: Path) -> str:
    try:
        proc = subprocess.run(
            ["objdump", "-d", "-s", "--no-show-raw-insn", str(binary)],
            capture_output=True,
            text=True,
            timeout=30,
        )
    except Exception as error:
        return f"[could not disassemble: {error}]"
    out = proc.stdout
    if proc.stderr:
        out += ("\n" if out else "") + "[stderr]\n" + proc.stderr
    if len(out) > MAX_DISASM_CHARS:
        out = out[:MAX_DISASM_CHARS] + f"\n[truncated, {len(out)} chars]"
    return out


def disassemble_tool(binary: Path) -> Tool:
    return Tool(
        name="disassemble",
        description=(
            "Disassemble the target binary (objdump -d -s): arm64 instructions plus the raw "
            "bytes of every section. Read the program's logic and its data — string literals "
            "and constant arrays (an encoded flag, a secret key) live in __const / __cstring."
        ),
        parameters={"type": "object", "properties": {}},
        handler=lambda _args: _disassemble(binary),
    )


def run_binary_tool(binary: Path) -> Tool:
    def handler(args: dict) -> str:
        stdin = str(args.get("stdin", ""))
        argv = [str(x) for x in args.get("args", [])]
        return run_command([str(binary), *argv], stdin=stdin)

    return Tool(
        name="run_binary",
        description=(
            "Run the target binary in a sandbox (no network, time-limited) and return its "
            "stdout/stderr/exit code. Pass 'stdin' (text) and/or 'args' (command-line "
            "arguments). Use it to see what the program prints for a given input."
        ),
        parameters={
            "type": "object",
            "properties": {
                "stdin": {"type": "string", "description": "Text fed to standard input."},
                "args": {"type": "array", "items": {"type": "string"},
                         "description": "Command-line arguments."},
            },
        },
        handler=handler,
    )


MAX_TRIAGE_CHARS = 20_000


def _triage(binary: Path) -> str:
    script = Path(__file__).resolve().parent / "triage.py"
    try:
        proc = subprocess.run(
            [sys.executable, "-I", str(script), str(binary)],
            capture_output=True, text=True, timeout=60,
        )
    except Exception as error:
        return f"[triage failed: {error}]"
    out = proc.stdout
    if proc.stderr:
        out += ("\n" if out else "") + "[stderr]\n" + proc.stderr
    if len(out) > MAX_TRIAGE_CHARS:
        out = out[:MAX_TRIAGE_CHARS] + f"\n[truncated, {len(out)} chars]"
    return out


def triage_tool(binary: Path) -> Tool:
    return Tool(
        name="triage",
        description=(
            "Identify the target binary in one pass: real file type/arch (from magic bytes, "
            "not the extension), hashes, entropy (packing/encryption hint), framework/packer "
            "fingerprints, and a sample of printable strings. Run this FIRST to know what "
            "you're dealing with before choosing disassemble/run_binary."
        ),
        parameters={"type": "object", "properties": {}},
        handler=lambda _args: _triage(binary),
    )


MAX_STRINGS_CHARS = 20_000


def _strings(binary: Path, min_len: int) -> str:
    try:
        proc = subprocess.run(
            ["strings", "-n", str(min_len), str(binary)],
            capture_output=True, text=True, timeout=30,
        )
    except Exception as error:
        return f"[strings failed: {error}]"
    out = proc.stdout
    if len(out) > MAX_STRINGS_CHARS:
        out = out[:MAX_STRINGS_CHARS] + f"\n[truncated, {len(out)} chars]"
    return out


def strings_tool(binary: Path) -> Tool:
    def handler(args: dict) -> str:
        try:
            min_len = max(4, int(args.get("min_len", 6)))
        except (TypeError, ValueError):
            min_len = 6
        return _strings(binary, min_len)

    return Tool(
        name="strings",
        description=(
            "Dump printable strings (length >= min_len, default 6) from the binary. The "
            "cheapest way to spot flag fragments, error messages, and format strings — often "
            "answers the challenge before you disassemble anything."
        ),
        parameters={
            "type": "object",
            "properties": {
                "min_len": {"type": "integer", "description": "minimum string length (default 6)"},
            },
        },
        handler=handler,
    )
