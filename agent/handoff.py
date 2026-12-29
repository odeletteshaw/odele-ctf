"""Typed handoff note passed between team agents.

Replaces ad-hoc ``context_text`` string concatenation with the structured
fields of the manual's 交接单最少字段. Pure data structure, no I/O.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass
class Handoff:
    challenge: str = ""
    status: str = ""
    sender: str = ""
    receiver: str = ""
    question: str = ""
    materials: str = ""
    confirmed: str = ""
    assumptions: str = ""
    done: str = ""
    acceptance: str = ""
    deadline: str = ""
    next_check: str = ""

    def to_context(self) -> str:
        """Render non-empty fields as ``### <field>\\n<value>`` blocks for prompts."""
        blocks: list[str] = []
        for name in self.__dataclass_fields__:
            value = getattr(self, name)
            if isinstance(value, str):
                value = value.strip()
            if value:
                blocks.append(f"### {name}\n{value}")
        return "\n\n".join(blocks)


# Role kind -> {handoff field: (output keys, ...)}. First non-empty key wins;
# fields not covered by the mapping (or whose source is missing) stay "".
_SOURCES: dict[str, dict[str, tuple[str, ...]]] = {
    "expert": {
        "confirmed": ("evidence",),
        "done": ("summary",),
        "question": ("question", "findings"),
    },
    "recon": {
        "confirmed": ("findings",),
        "assumptions": ("assumptions", "hypotheses", "exclusions"),
    },
    "triager": {
        "challenge": ("primary",),
        "question": ("missing",),
        "assumptions": ("candidates",),
        "confirmed": ("notes",),
        "done": ("difficulty",),
    },
    "reviewer": {
        "done": ("verdict",),
        "acceptance": ("reasons",),
        "question": ("needs",),
        "confirmed": ("flags",),
    },
}


def _text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, (list, tuple)):
        return "\n".join(part for part in (_text(item) for item in value) if part)
    if isinstance(value, dict):
        return "\n".join(
            f"{key}: {text}" for key, item in value.items()
            if (text := _text(item))
        )
    return str(value).strip()


def handoff_for(kind: str, output: dict | None) -> Handoff:
    """Build a Handoff from a role's JSON output dict according to its kind."""
    handoff = Handoff()
    sources = _SOURCES.get(kind or "")
    if not sources or not isinstance(output, dict):
        return handoff
    for field_name, keys in sources.items():
        for key in keys:
            text = _text(output.get(key))
            if text:
                setattr(handoff, field_name, text)
                break
    return handoff
