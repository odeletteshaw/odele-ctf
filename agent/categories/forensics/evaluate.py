"""Run the forensics agent against local challenges. Text challenges expose DESCRIPTION and
make(flag) -> str; large-artifact challenges expose make(flag) -> Workspace. See CLAUDE.md 出题规范.

Usage: python agent/categories/forensics/evaluate.py [name ...]
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from agent.categories.forensics.local import CHALLENGES, run  # noqa: E402
from agent.local_trial import evaluate_local  # noqa: E402


if __name__ == "__main__":
    evaluate_local(CHALLENGES, sys.argv[1:], run)
