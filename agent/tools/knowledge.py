"""search_knowledge agent capability: on-demand retrieval of technique writeups.

Keeps the system prompt small (it only carries the one-line index) while still
letting the agent pull up the full, concrete exploitation steps when it needs a
specific technique.
"""

import re

from agent.loop import FLAG_PATTERN, GENERAL_FLAG_PATTERN, Tool
from agent.skills import resolve as resolve_skills, search as search_skills


def redact_flags(text: str) -> str:
    """Past-solve writeups quote their own flags. Those belong to OTHER challenges: if
    they reach the transcript they become submission candidates for this one."""
    text = FLAG_PATTERN.sub("<flag 已隐去>", text)
    return GENERAL_FLAG_PATTERN.sub(
        lambda m: m.group(0) if re.search(r"[:;]", m.group(0)) else "<flag 已隐去>", text)


def knowledge_tool(category: str) -> Tool:
    # Skill-library cards bound to this category (tag:<category>) — the merged reference
    # corpus (PayloadsAllTheThings payloads + Hello-CTF imported cards). Resolved once so
    # every query shares the same idf-weighted corpus.
    skill_items = resolve_skills([f"tag:{category}"], category=category) if category else []

    def handler(args: dict) -> str:
        query = str(args.get("query", "")).strip()
        if not query:
            return "Error: 'query' is required"
        parts: list[str] = []
        # skill-library reference cards (PayloadsAllTheThings + Hello-CTF + technique cards)
        if skill_items:
            found = search_skills(skill_items, query, limit=2, max_chars=5000)
            if found:
                parts.append(found)
        if not parts:
            return f"No skill matches {query!r}. Try fewer / more general keywords."
        return redact_flags("\n" + "\n\n---\n\n".join(parts) + "\n")

    return Tool(
        name="search_knowledge",
        description=(
            "Search the skill-library reference cards by keyword and return the full "
            "writeups. Use it when you've identified a vulnerability class and need concrete "
            "exploitation steps."
        ),
        parameters={
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "Keywords, e.g. 'SQL 注入过滤绕过', '反序列化', 'X-Forwarded-For'",
                }
            },
            "required": ["query"],
        },
        handler=handler,
        flag_source=False,  # library text is never evidence from the current target
    )
