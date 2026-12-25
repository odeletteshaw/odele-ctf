"""Distill the harvested markdown cards into compact memory lessons.

Reads agent/skill_library/harvested/*.md, compresses each verbose card into a short
{category, signal, action, pitfall} lesson via the LLM, and writes it to the lessons table
through agent.memory.add_lesson (embedding + near-duplicate merge). Re-running is safe.

Usage:
    python scripts/distill_harvested.py [--dry-run] [--delete]

--dry-run  prints what each card would become without writing or deleting.
--delete   deletes a card file after its lesson is written (add/merge).
"""

import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from agent import skills  # noqa: E402
from agent.loop import complete  # noqa: E402
from backend.db import DEFAULT_PATH  # noqa: E402
from backend.memory.switch import legacy_enabled  # noqa: E402
from agent.memory import add_lesson  # noqa: E402

PROMPT = (
    "你是知识蒸馏器。把下面这张 CTF 收割卡压缩成一条可复用的紧凑教训，只输出一个 JSON 对象：\n"
    '{"category": "方向，从 web/crypto/misc/forensics/pwn/reverse/ai/cloud/blockchain/ics/iot/ir/pentest 里选",\n'
    ' "signal": "触发信号/指纹，一句话，<=80字",\n'
    ' "action": "可复用的做法/方法，几句话，<=150字",\n'
    ' "pitfall": "坑/反例/易错点，<=100字，没有就填空串"}\n'
    "只输出这一个 JSON 对象，不要任何其它文字、不要代码块围栏。"
    "只保留通用可复用的技术；去掉具体题目名、flag、目标域名/IP、一次性 payload。"
)


def _parse_json(text: str) -> dict | None:
    text = (text or "").strip()
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        return None
    try:
        data = json.loads(m.group(0))
        return data if isinstance(data, dict) else None
    except (json.JSONDecodeError, TypeError):
        return None


def main() -> None:
    if not legacy_enabled(DEFAULT_PATH):
        raise SystemExit("Legacy import disabled for this database")
    dry = "--dry-run" in sys.argv
    delete = "--delete" in sys.argv
    done = added = merged = skipped = 0
    for entry in skills.entries():
        if entry["kind"] != "harvested":
            continue
        body = skills.read(entry)
        lesson = _parse_json(complete(PROMPT, body[:4000]))
        if not lesson:
            print(f"skip {entry['id']}: LLM 未产出有效 JSON")
            skipped += 1
            continue
        category = str(lesson.get("category") or "").strip()
        if category not in skills.DIRECTIONS:
            # fall back to the stamped domain when the LLM picks an odd category
            category = (entry.get("domain") or [""])[0]
        if category not in skills.DIRECTIONS:
            print(f"skip {entry['id']}: 无有效方向 {category!r}")
            skipped += 1
            continue
        signal = str(lesson.get("signal") or "").strip()
        action = str(lesson.get("action") or "").strip()
        pitfall = str(lesson.get("pitfall") or "").strip()
        if not signal or not action:
            print(f"skip {entry['id']}: signal/action 为空")
            skipped += 1
            continue
        done += 1
        if dry:
            print(f"[dry] {entry['id']} -> {category} | {signal[:50]}")
            continue
        result = add_lesson(category, signal, action, pitfall, True)
        if result["status"] == "added":
            added += 1
        elif result["status"] == "merged":
            merged += 1
        else:
            skipped += 1
        print(f"{entry['id']}: {result['status']}"
              + (f" (sim {result.get('score', 0):.2f})" if "score" in result else ""))
        if delete and result["status"] in ("added", "merged"):
            entry["path"].unlink(missing_ok=True)
    print(f"done={done} added={added} merged={merged} skipped={skipped}"
          + (" [dry-run]" if dry else "") + (" [deleted files]" if delete else ""))


if __name__ == "__main__":
    main()
