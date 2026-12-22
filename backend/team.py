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
            return normalize_team(stored)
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
