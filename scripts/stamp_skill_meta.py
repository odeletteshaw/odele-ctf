"""Stamp stage/domain/phase frontmatter onto every skill card (idempotent).

Defaults derive from kind (subdir) + existing tags, exactly matching the runtime
fallbacks in agent.skills, so re-running is safe and a card that already declares a
value keeps it. Usage:

    python scripts/stamp_skill_meta.py [--check]
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from agent import skills  # noqa: E402
from agent.skills import (  # noqa: E402
    _KIND_BY_DIR,
    derive_domain,
    derive_phase,
    derive_stage,
)


def _serialize(domain: list[str]) -> str:
    return "[" + ", ".join(domain) + "]"


def restamp(text: str, stage: str, domain: list[str], phase: str) -> str:
    """Insert/refresh stage/domain/phase right after the `tags` line (or at block end)."""
    lines = text.split("\n")
    if not lines or lines[0].strip() != "---":
        return text
    close = None
    for i in range(1, len(lines)):
        if lines[i].strip() == "---":
            close = i
            break
    if close is None:
        return text
    body = "\n".join(lines[close + 1:]).lstrip("\n")
    out: list[str] = []
    inserted = False
    for line in lines[1:close]:
        key = line.split(":", 1)[0].strip() if ":" in line else ""
        if key in ("stage", "domain", "phase"):
            continue  # re-emitted canonically below
        out.append(line)
        if key == "tags" and not inserted:
            out.append(f"stage: {stage}")
            out.append(f"domain: {_serialize(domain)}")
            out.append(f"phase: {phase}")
            inserted = True
    if not inserted:
        out.append(f"stage: {stage}")
        out.append(f"domain: {_serialize(domain)}")
        out.append(f"phase: {phase}")
    return "---\n" + "\n".join(out) + "\n---\n\n" + body


def main() -> None:
    check = "--check" in sys.argv
    changed = 0
    for path in sorted(skills.LIBRARY.rglob("*.md")):
        if path.name in skills.SKIP_FILES:
            continue
        text = path.read_text(encoding="utf-8")
        meta, _ = skills._parse_frontmatter(text)
        rel = path.relative_to(skills.LIBRARY)
        kind = _KIND_BY_DIR.get(rel.parts[0] if len(rel.parts) > 1 else "", "reference")
        skill_id = str(meta.get("id") or path.stem)
        stage = str(meta.get("stage") or "").strip() or derive_stage(kind)
        domain = derive_domain(meta, skill_id)
        phase = derive_phase(meta, skill_id, kind)
        updated = restamp(text, stage, domain, phase)
        if updated != text:
            changed += 1
            if not check:
                path.write_text(updated, encoding="utf-8")
    verb = "would stamp" if check else "stamped"
    print(f"{verb} {changed} cards")


if __name__ == "__main__":
    main()
