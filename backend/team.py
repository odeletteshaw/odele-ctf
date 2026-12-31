"""Team configuration: one lead plus a flat pool of worker roles.

The lead is the only role that receives the user's command; it assigns DAG nodes to
workers (no fixed pipeline). Roles bind skills from the flat library by id or tag
(`tag:web`); there are no per-role skill directories.

Stored in the settings table and edited on the Team page. Legacy configs
(lead/recon/expert/reporter + pack ids) are migrated on load.
"""

import json
from pathlib import Path

from agent.team_config import (
    DEFAULT_TEAM, LEAD_ROLE, WORKER_ROLE, _clean_selector, _slug,
    default_team, normalize_team,
)
from backend.settings import settings

LEGACY_PATH = Path.home() / ".odele-ctf" / "team.json"

# 新编排引入的五个固定岗位（A04 题目研判 / A05 资料研究 / A06 OSINT / A12 通用编程 /
# A14 独立审核）。旧存档可能没有这些 kind：load_team 时按缺补齐，否则 A04/A14/采用
# 闸门会静默失效（triager/reviewer 为 None → 跳过研判与审核）。
NEW_ROLE_KINDS = ("triager", "researcher", "osint", "programmer", "reviewer")


def _backfill_new_roles(team: list[dict]) -> list[dict]:
    """Return the five new fixed roles whose kind is absent from `team`.

    Sourced from DEFAULT_TEAM (via default_team(), already normalized) so the defaults
    stay in one place; user's custom roles are preserved, and a custom role that already
    claimed one of these ids is left alone (the default gets a suffixed id instead).
    """
    present = {m.get("kind") for m in team}
    used_ids = {m.get("id") for m in team}
    additions: list[dict] = []
    for member in default_team():
        if member["kind"] not in NEW_ROLE_KINDS or member["kind"] in present:
            continue
        addition = dict(member)
        member_id = addition["id"]
        suffix = 2
        while member_id in used_ids:
            member_id = f"{addition['id']}-{suffix}"
            suffix += 1
        addition["id"] = member_id
        used_ids.add(member_id)
        additions.append(addition)
    return additions


def _backfill_post_fields(team: list[dict]) -> None:
    """Fill center/a_code onto existing roles from the default roster (16-post fields).

    Saved rosters that predate the center/a_code refactor have no such fields, and
    normalize_team copies them verbatim — so lead / the five core experts /
    knowledge-harvester / reporter would stay empty and land in the "未分组" bucket.
    Match against DEFAULT_TEAM by id (ids are stable) and fill the assigned fields.
    Extension-direction experts, recon, explorer and ctf2 legitimately stay empty.
    """
    defaults = {m["id"]: m for m in default_team()}
    for member in team:
        src = defaults.get(member["id"])
        if not src:
            continue
        if not member.get("center") and src.get("center"):
            member["center"] = src["center"]
        if not member.get("a_code") and src.get("a_code"):
            member["a_code"] = src["a_code"]


def _legacy_file_team() -> list[dict] | None:
    if not LEGACY_PATH.exists():
        return None
    try:
        members = json.loads(LEGACY_PATH.read_text()).get("members")
    except (OSError, ValueError):
        return None
    return members if isinstance(members, list) and members else None


def load_team() -> list[dict]:
    stored = settings.get("team")
    if isinstance(stored, list) and stored:
        if all(isinstance(m, dict) and m.get("role") for m in stored):
            team = normalize_team(stored)
            _backfill_post_fields(team)
            team.extend(_backfill_new_roles(team))
            return team
        settings.set("team", DEFAULT_TEAM)
        return default_team()
    if _legacy_file_team():
        settings.set("team", DEFAULT_TEAM)
        return default_team()
    return default_team()


def save_team(members: list[dict]) -> int:
    cleaned = normalize_team(members)
    # keep exactly one lead at most: promote the first lead, demote the rest
    leads = [m for m in cleaned if m["role"] == LEAD_ROLE]
    if len(leads) > 1:
        for extra in leads[1:]:
            extra["role"] = WORKER_ROLE
            extra["kind"] = "worker"
    if cleaned:
        settings.set("team", cleaned)
    return len(cleaned)


def create_role(name: str, description: str = "", skills: list[str] | None = None) -> dict:
    """Add a flat worker role (invoked on demand by the lead)."""
    name = name.strip()
    if not name:
        raise ValueError("name is required")
    team = load_team()
    used = {m["id"] for m in team}
    base = _slug(name)
    member_id = base
    suffix = 2
    while member_id in used:
        member_id = f"{base}-{suffix}"
        suffix += 1
    selectors = []
    for raw in skills or []:
        mapped = _clean_selector(raw)
        if mapped and mapped not in selectors:
            selectors.append(mapped)
    member = {
        "id": member_id,
        "role": WORKER_ROLE,
        "kind": "custom",
        "name": name[:80],
        "directions": [],
        "description": description[:500],
        "skills": selectors,
        "mcp": [],
    }
    team.append(member)
    save_team(team)
    return member


def delete_role(member_id: str) -> bool:
    team = load_team()
    kept = [m for m in team if m.get("id") != member_id or m["role"] == LEAD_ROLE]
    if len(kept) == len(team):
        return False
    save_team(kept)
    return True
