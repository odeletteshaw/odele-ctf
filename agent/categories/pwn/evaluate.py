"""Run the pwn agent against the local simulated targets. Each module exposes DESCRIPTION
and make(flag) -> Process. See CLAUDE.md 出题规范.

Usage: python agent/categories/pwn/evaluate.py [name ...]
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from agent.evaluate import benchmark  # noqa: E402
from agent.categories.pwn.local import SIMULATED, run_fixture  # noqa: E402
from agent.categories.pwn.challenges import real_ret2win  # noqa: E402

CHALLENGES = {**SIMULATED, "real_ret2win": real_ret2win}


def _make(module, flag):
    return module.make(flag), flag, module is real_ret2win


def _solve(target, description, on_event=None):
    proc, expected, real = target
    if real:
        from agent.categories.pwn.agent import solve_real_pwn
        return solve_real_pwn(proc, description, on_event=on_event)
    return run_fixture(proc, description, expected, on_event=on_event)


def _cleanup(target):
    cleanup = getattr(target[0], "cleanup", None)
    if cleanup:
        cleanup()


if __name__ == "__main__":
    benchmark(CHALLENGES, sys.argv[1:], make=_make, solve=_solve, cleanup=_cleanup)
