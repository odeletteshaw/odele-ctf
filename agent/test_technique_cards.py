"""Technique cards merged into the flat skill library: 12 cards, stage=search, kind=reference.

Guards the knowledge/skill_library merge: the 12 hand-written technique cards from
agent/knowledge/techniques/ must land in the flat library with correct metadata so the
single `skills.search` retrieval can surface them.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from agent import skills as S  # noqa: E402


def test_technique_cards_imported():
    tech = [e for e in S.entries() if str(e["id"]).startswith("technique-")]
    assert len(tech) == 12, f"expected 12 technique cards, got {len(tech)}"
    assert all(e["stage"] == "search" and e["kind"] == "reference" and e["phase"] == "expert" for e in tech)
    assert all(e["domain"] for e in tech)
    web = [e for e in tech if e["domain"] == ["web"]]
    assert len(web) == 9, f"expected 9 web technique cards, got {len(web)}"


def test_technique_searchable():
    cards = S.resolve(["tag:web"], category="web")
    assert S.search(cards, "SQL 注入过滤绕过")


if __name__ == "__main__":
    test_technique_cards_imported()
    test_technique_searchable()
    print("PASS technique cards test")
