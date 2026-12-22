"""Run the agent against local challenges and report which it solved.

A fresh random flag per run means a correct answer cannot be guessed or memorized.
Usage: python agent/categories/web/evaluate.py [name ...]   (no names = run all)
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from agent.evaluate import benchmark  # noqa: E402
from agent.categories.web.local import run_fixture  # noqa: E402
from agent.categories.web.fixtures import close_fixture, start_fixture  # noqa: E402
from agent.categories.web.registry import CHALLENGES  # noqa: E402


def _make(module, flag):
    return start_fixture(module, flag), flag


def _solve(target, description, on_event=None):
    fixture, expected = target
    return run_fixture(fixture, description, expected, on_event=on_event)


if __name__ == "__main__":
    benchmark(CHALLENGES, sys.argv[1:], make=_make, solve=_solve,
              cleanup=lambda target: close_fixture(target[0]))
