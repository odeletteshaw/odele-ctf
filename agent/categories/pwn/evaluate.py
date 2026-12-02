"""Run the pwn agent against the local simulated targets. Each module exposes DESCRIPTION
and make(flag) -> Process. See CLAUDE.md 出题规范.

Usage: python agent/categories/pwn/evaluate.py [name ...]
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from agent.evaluate import benchmark  # noqa: E402
from agent.categories.pwn.agent import solve_pwn, solve_real_pwn  # noqa: E402
from agent.categories.pwn.challenges import canary_bypass, format_leak, integer_overflow, off_by_one, overflow_auth, real_ret2win, ret2win, shellcode, use_after_free  # noqa: E402

CHALLENGES = {
    "overflow_auth": overflow_auth,
    "ret2win": ret2win,
    "format_leak": format_leak,
    "integer_overflow": integer_overflow,
    "canary_bypass": canary_bypass,
    "shellcode": shellcode,
    "use_after_free": use_after_free,
    "off_by_one": off_by_one,
    "real_ret2win": real_ret2win,
}


def _make(module, flag):
    return module.make(flag)


def _solve(target, description, on_event=None):
    # Real-binary targets (PwnTarget) have a .binary; simulated targets are Process objects.
    if hasattr(target, "binary"):
        return solve_real_pwn(target, description, on_event=on_event)
    return solve_pwn(target, description, on_event=on_event)


def _cleanup(target):
    cleanup = getattr(target, "cleanup", None)
    if cleanup:
        cleanup()


if __name__ == "__main__":
    benchmark(CHALLENGES, sys.argv[1:], make=_make, solve=_solve, cleanup=_cleanup)
