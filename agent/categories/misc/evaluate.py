"""Run the misc agent against local challenges. Add modules to CHALLENGES as you build
them (each exposing DESCRIPTION and make(flag) -> str). See CLAUDE.md 出题规范.

Usage: python agent/categories/misc/evaluate.py [name ...]
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from agent.categories.misc.local import CHALLENGES, run  # noqa: E402
from agent.local_trial import evaluate_local  # noqa: E402


if __name__ == "__main__":
    evaluate_local(CHALLENGES, sys.argv[1:], run)
