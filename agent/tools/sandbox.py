"""The run_python agent capability. The sandbox engine lives in agent/sandbox.py; this
module only wraps it as a Tool, shared by every challenge category."""

from pathlib import Path

from agent.loop import Tool
from agent.sandbox import run_python


def python_tool(workdir: Path | None = None, allow_network: bool = False) -> Tool:
    """run_python. With a `workdir`, the sandbox runs in that persistent directory, so the
    code can read files a challenge placed there and keep state across calls.
    `allow_network=True` lifts the network block (real platform challenges)."""
    net_note = ("network enabled (you may query libc.rip / libcdb / the internet)"
                if allow_network else "no network")
    description = (
        f"Run Python 3 code in an isolated subprocess ({net_note}, time-limited) and return "
        "its stdout/stderr. Use it for anything that needs real computation: base64/hex, "
        "hashing and HMAC, signing or forging tokens, brute-forcing a weak secret, or "
        "breaking a cipher. numpy and scipy are available for vectorized/linear-algebra work; "
        "pwntools is available too (p32/p64/u32/u64, cyclic, and fmtstr_payload for building "
        "format-string write payloads). "
        "For a brute-force too slow in pure Python (e.g. a 32-bit keyspace), write a small C "
        "program and compile+run it with subprocess: subprocess.run(['clang','-O3','x.c',"
        "'-o','x']) then subprocess.run(['./x']). Print your results."
    )
    if workdir is not None:
        description += (
            " Your code runs in a PERSISTENT working directory that already holds the "
            "challenge's artifact files — list them with os.listdir('.') and read them with "
            "open(); they stay on disk across calls, so read from disk instead of re-pasting."
        )
    return Tool(
        name="run_python",
        description=description,
        parameters={
            "type": "object",
            "properties": {"code": {"type": "string", "description": "Python 3 source to run"}},
            "required": ["code"],
        },
        handler=lambda args: run_python(args.get("code", ""), workdir=workdir,
                                        allow_network=allow_network),
    )
