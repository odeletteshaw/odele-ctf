"""Pwn / binary exploitation category. The agent exploits a SIMULATED vulnerable process
(see pwn/process.py) through two tools: send_input (deliver a payload, read the output) and
run_python (compute offsets, pack addresses, decode leaks). Targets are modeled against
virtual memory — no real binary, no real shell — so the category is hermetic like web.

Challenge interface: each module in pwn/challenges/ exposes DESCRIPTION (the task, usually
with a short source snippet and any given addresses) and make(flag) -> Process.

Usage: python agent/categories/pwn/evaluate.py [name ...]
"""

import argparse
import importlib
import secrets
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from agent.loop import SolveResult, Tool, solve  # noqa: E402
from agent.categories.pwn.process import Process  # noqa: E402
from agent.tools.process import process_tool  # noqa: E402
from agent.tools.pwn_bin import disassemble_tool, run_binary_tool, send_input_tool  # noqa: E402
from agent.tools.sandbox import python_tool  # noqa: E402

SYSTEM_PROMPT = """You are solving a binary-exploitation (pwn) CTF challenge against a target
process. Your tools:
- send_input(hex | text): deliver a payload to the target and read its output. Use 'hex' for
  payloads containing packed addresses or other non-printable bytes.
- run_python(code): compute the payload — find the overflow offset, pack addresses little-
  endian (struct.pack('<Q', addr)), build format strings, decode leaked hex. No network.

Typical techniques: overflow a buffer to overwrite an adjacent variable or a saved return
address; redirect execution to a win function whose address you were given; exploit a format
string (%p/%x/%s, positional %N$p) to leak memory. The challenge text often includes a source
snippet and any addresses you need — read it closely for buffer sizes and layout.

Flags look like flag{...}. When the target prints the flag, end your final message with it on
its own line."""


def pwn_tools(proc: Process) -> list[Tool]:
    return [process_tool(proc), python_tool()]


def solve_pwn(proc: Process, description: str, model: str | None = None,
              max_turns: int = 30, on_event=None) -> SolveResult:
    return solve(pwn_tools(proc), SYSTEM_PROMPT, description, model=model,
                 max_turns=max_turns, on_event=on_event)


REAL_SYSTEM_PROMPT = """You are solving a binary-exploitation (pwn) CTF challenge against a REAL
x86_64 Linux binary (compiled -no-pie, no stack protector). Your tools:
- disassemble: dump the binary's x86_64 instructions and section bytes (objdump). Find the
  win() function's address and any `ret` gadget addresses here.
- run_binary: run the binary in the sandbox with optional stdin (text); read what it prints.
- send_input(hex | text | file): deliver a payload (use 'hex' for packed addresses / NUL bytes,
  or 'file' = a payload file written by run_python — preferred for long payloads).
- run_python: compute the overflow offset, pack addresses little-endian (struct.pack('<Q', addr)).

Typical flow: disassemble to find win()'s address and the buffer/stack layout; compute padding
(buffer size + 8 for the saved rbp on x86_64); pack the address; send_input the payload. On
x86_64, if jumping to win crashes on an aligned SSE instruction (e.g. movaps in printf/getenv),
insert a `ret` gadget before win to re-align the stack (payload = padding + p64(ret) + p64(win)).

If the binary is 32-bit (`file` / disassemble reports "ELF 32-bit ... Intel 80386"), the calling
convention is cdecl, NOT x86_64 — several things change:
- pack addresses as 4 bytes with struct.pack('<I') (p32), not '<Q'.
- the saved ebp is 4 bytes, so offset to the saved return address = buffer size + 4 (not +8).
- function arguments go on the STACK (above the return address), not in registers. To chain
  several functions (e.g. win1 -> win2 -> flag), use each next function's address as the previous
  function's return address; each function then reads its argument at [ebp+8] — the dword right
  after its own return-address slot. No pop-ret gadget is needed.
- when a function checks an argument against a magic constant (`cmp [ebp+8], imm`), recover the
  constant's exact width from the machine-code bytes (objdump shows e.g. `81 7d 08 ad aa aa ba`
  -> little-endian 0xbaaaaaad); never count hex digits by eye.

Environment note — the host is macOS arm64, so you CANNOT execute this x86_64 Linux ELF
locally. That is expected and does not block ret2libc: everything you need is either static or
leaked from the remote. In run_python:
- pwntools is importable (`from pwn import *` — use `ELF(binary)` for .plt/.got/.symbols and
  `ROP(binary)` for gadgets), as are `elftools` and `capstone`.
- The CLI helpers `checksec`, `ROPgadget`, `readelf.py`, `pwn`, `libcdb` live in the venv bin,
  reachable at `Path(sys.executable).parent / '<name>'`. Do NOT conclude they are missing just
  because `shutil.which('checksec')` returned None — `shutil.which` searches PATH, not the venv
  bin; call the tool by that absolute path, or import the Python library instead.
- gdb is not available, and you never need it: identify the libc build from a leaked address
  offset (libc_db below), not by running or debugging the binary.

For ret2libc (leak a GOT address, then call system("/bin/sh")): the sandbox has NO network, so
you cannot query libc.rip. Instead the offline libc offset DB is importable from run_python:
`import libc_db; libc_db.lookup(write=0x..., read=0x...)` returns the matched libc build and the
resolved `system`/`str_bin_sh` absolute addresses (or `libc_db.render(...)` for a readable
result). Leak TWO symbols (write + read, or puts + read) to disambiguate — a single symbol's
low 12 bits collides across builds — and confirm the returned `base` is page-aligned.

The flag is printed by win() via the FLAG environment variable. Flags look like flag{...}.
When the target prints the flag, end your final message with it on its own line.

IMPORTANT for monitored remote targets: when your ROP chain calls system()/execve() to spawn
a shell, do NOT put a garbage fake return address (e.g. 0xdeadbeef or 'BBBB') after the
function address. After the shell spawns, system() returns to that garbage address and the
parent process SIGSEGVs — and on monitored CTF servers this kills the whole process group
(including the just-spawned shell) before you can send commands. Use a VALID address for the
fake return (e.g. loop back into the vulnerable function) so the parent stays alive.
"""


def real_pwn_tools(target) -> list[Tool]:
    return [disassemble_tool(target.binary),
            run_binary_tool(target.binary, target.env()),
            send_input_tool(target.binary, target.env()),
            python_tool()]


def solve_real_pwn(target, description: str, model: str | None = None,
                   max_turns: int = 30, on_event=None) -> SolveResult:
    return solve(real_pwn_tools(target), REAL_SYSTEM_PROMPT, description, model=model,
                 max_turns=max_turns, on_event=on_event)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("challenge", help="challenge module name under pwn/challenges/")
    parser.add_argument("--model", default=None)
    args = parser.parse_args()
    module = importlib.import_module(f"agent.categories.pwn.challenges.{args.challenge}")
    flag = f"flag{{{secrets.token_hex(12)}}}"
    proc = module.make(flag)
    result = solve_pwn(proc, module.DESCRIPTION, args.model)
    print(f"\nflag: {result.flag}  (real: {flag})  tool calls: {result.tool_calls}")


if __name__ == "__main__":
    main()
