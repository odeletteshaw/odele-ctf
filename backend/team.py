"""Team configuration: one lead plus a flat pool of worker roles.

The lead is the only role that receives the user's command; it assigns DAG nodes to
workers (no fixed pipeline). Roles bind skills from the flat library by id or tag
(`tag:web`); there are no per-role skill directories.

Stored in the settings table and edited on the Team page. Legacy configs
(lead/recon/expert/reporter + pack ids) are migrated on load.
"""

import json
import re
from pathlib import Path

from backend.settings import settings

LEGACY_PATH = Path.home() / ".odele-ctf" / "team.json"

LEAD_SKILLS = ["lead-method", "hello-ctf-skill", "hello-ctf-taxonomy"]
RECON_SKILLS = ["recon-method", "tag:recon", "hello-ctf-skill", "hello-ctf-taxonomy"]

DIRECTION_LABELS = {
    "web": "Web", "crypto": "Crypto", "misc": "Misc", "forensics": "Forensics",
    "pwn": "Pwn", "reverse": "Reverse", "ai": "AI", "cloud": "云安全",
    "blockchain": "区块链", "ics": "工控", "iot": "IoT", "ir": "应急响应",
    "pentest": "渗透测试",
}

# Default direction experts map to actual CTF challenge categories. "pentest" and "ir"
# are whole methodologies (recon → exploit → post-exploit / blue-team response), not
# challenge types: a pentest expert structurally subsumes the recon role and overlaps
# every category expert, so they are left out of the default roster (the labels stay,
# so a hand-made role bound to those directions still renders and routes).
DEFAULT_EXPERT_DIRECTIONS = [d for d in DIRECTION_LABELS if d not in {"pentest", "ir"}]
# 方向侦察员覆盖全部方向（含 pentest/ir 的侦察视角）。
DEFAULT_RECON_DIRECTIONS = list(DIRECTION_LABELS.keys())

DEFAULT_TEAM = [
    {"id": "lead", "role": "lead", "kind": "lead", "name": "团队长", "directions": [],
     "skills": LEAD_SKILLS,
     "description": "唯一接收用户命令的角色：拆解 DAG、分派扁平角色、汇总结果、提交审批"},
    {"id": "recon", "role": "worker", "kind": "recon", "name": "通用侦察员", "directions": [],
     "skills": RECON_SKILLS,
     "description": "大类不确定时的通用前置侦察：枚举入口与参数、识别技术栈与框架/中间件指纹、"
                    "摸清路由与泄露面（备份/.git/源码/注释/元数据）及防御形状（过滤器、可用对象）。"
                    "只摸清不利用，产出带原始请求/响应证据的事实清单与排除项"},
    *[
        {"id": f"recon-{direction}", "role": "worker", "kind": "recon",
         "name": f"{DIRECTION_LABELS[direction]} 侦察员", "directions": [direction],
         "skills": ["recon-method", f"tag:{direction}", "hello-ctf-skill", "hello-ctf-taxonomy"],
         "description": f"{DIRECTION_LABELS[direction]} 方向前置侦察：只摸清不利用，"
                        f"产出该方向的事实清单、可利用信息与排除项，交给探索者与方向专家"}
        for direction in DEFAULT_RECON_DIRECTIONS
    ],
    {"id": "explorer", "role": "worker", "kind": "explorer", "name": "探索者", "directions": [],
     "skills": ["common-method", "hello-ctf-skill", "hello-ctf-taxonomy"],
     "description": "基于侦察事实推演攻击面假设清单（每条标注置信度与建议验证的方向专家），"
                    "只读技能库、不碰目标、不做真正解题"},
    *[
        {"id": f"expert-{direction}", "role": "worker", "kind": "expert",
         "name": f"{DIRECTION_LABELS[direction]} 渗透测试开发工程师", "directions": [direction],
         "skills": ["common-method", "exploit-dev-loop", f"tag:{direction}"],
         "description": f"{DIRECTION_LABELS[direction]} 方向渗透测试开发工程师，完整开发链：静态分析 → "
                        "寻找注入链 → 编写 exp 程序 → 本地验证 → 打目标 → 读输出调试迭代 → 拿 flag → 留复盘素材"}
        for direction in DEFAULT_EXPERT_DIRECTIONS
    ],
    {"id": "knowledge-harvester", "role": "worker", "kind": "harvest",
     "name": "知识收割员", "directions": [],
     "skills": ["harvest-method"],
     "description": "从本次解题中沉淀此前未覆盖的可复用教训写入记忆系统（recall_lesson 查重、"
                    "harvest_lesson 写入，signal/action/pitfall 三字段）；已有覆盖则跳过，"
                    "一题最多 2 条新教训，避免记忆冗杂"},
    {"id": "reporter", "role": "worker", "kind": "reporter", "name": "报告收集员",
     "directions": [], "skills": ["reporter-method"],
     "description": "整理题解与团队复盘：分工、关键发现、利用链、成败原因"},
    {"id": "ctf2", "role": "worker", "kind": "ctf2", "name": "CTF2 平台", "directions": [],
     "skills": [],
     "description": "CTF2 平台操作角色：whoami 查身份/配额、next_challenges 拿题、"
                    "start_environment 开环境、submit_flag 提交 flag，只用 MCP 工具不碰解题"},
]

LEAD_ROLE = "lead"
WORKER_ROLE = "worker"
VALID_ROLES = {LEAD_ROLE, WORKER_ROLE}
VALID_KINDS = {"lead", "recon", "expert", "explorer", "reporter", "custom", "worker", "harvest", "ctf2"}

OLD_PACK_MAP = {
    "lead": "lead-method",
    "recon": "tag:recon",
    "reporter": "reporter-method",
    "experts/_common": "common-method",
}


def _slug(text: str) -> str:
    text = re.sub(r"[^\w一-鿿-]+", "-", text.strip().lower())
    return re.sub(r"-+", "-", text).strip("-") or "role"


def _clean_selector(selector) -> str | None:
    selector = str(selector).strip()
    if not selector or selector.startswith("/") or ".." in selector:
        return None
    if not re.fullmatch(r"[\w一-鿿:./*-]+", selector):
        return None
    return selector


def _migrate_selector(selector: str) -> str | None:
    """Map old skill-pack ids to flat-library selectors."""
    if selector in OLD_PACK_MAP:
        return OLD_PACK_MAP[selector]
    if selector.startswith("experts/"):
        direction = selector.split("/", 1)[1]
        return "common-method" if direction == "_common" else f"tag:{direction}"
    if selector.startswith("roles/"):
        return None
    return selector


def _default_skills(role: str, kind: str, directions: list[str]) -> list[str]:
    if role == LEAD_ROLE:
        return list(LEAD_SKILLS)
    if kind == "recon":
        return list(RECON_SKILLS)
    if kind == "expert":
        packs = ["common-method", "exploit-dev-loop"]
        packs += [f"tag:{d}" for d in directions]
        return packs
    if kind == "reporter":
        return ["reporter-method"]
    return []


def _legacy_file_team() -> list[dict] | None:
    if not LEGACY_PATH.exists():
        return None
    try:
        members = json.loads(LEGACY_PATH.read_text()).get("members")
    except (OSError, ValueError):
        return None
    return members if isinstance(members, list) and members else None


def _normalize(members: list) -> list[dict]:
    """Give every member a stable id, map legacy roles, and normalize skill selectors."""
    cleaned: list[dict] = []
    used: set[str] = set()
    for m in members or []:
        if not isinstance(m, dict):
            continue
        old_role = str(m.get("role") or "")
        if old_role in {"lead", LEAD_ROLE}:
            role, kind = LEAD_ROLE, "lead"
        else:
            role = WORKER_ROLE
            kind = str(m.get("kind") or old_role or "worker")
            if kind not in VALID_KINDS:
                kind = "worker"
        name = str(m.get("name") or kind).strip()[:80] or kind
        base = str(m.get("id") or _slug(name))[:60]
        member_id = base
        suffix = 2
        while member_id in used:
            member_id = f"{base}-{suffix}"
            suffix += 1
        used.add(member_id)
        directions = [str(d) for d in (m.get("directions") or [])]
        if "skills" in m:
            raw_skills = m.get("skills") or []
        else:
            raw_skills = _default_skills(role, kind, directions)
        skills: list[str] = []
        for raw in raw_skills:
            mapped = _migrate_selector(_clean_selector(raw) or "")
            if mapped and mapped not in skills:
                skills.append(mapped)
        cleaned.append({
            "id": member_id,
            "role": role,
            "kind": kind,
            "name": name,
            "directions": directions,
            "description": str(m.get("description") or "")[:500],
            "skills": skills,
            "mcp": m.get("mcp") if isinstance(m.get("mcp"), list) else [],
        })
    return cleaned


def load_team() -> list[dict]:
    stored = settings.get("team")
    if isinstance(stored, list) and stored:
        if all(isinstance(m, dict) and m.get("role") for m in stored):
            return _normalize(stored)
        settings.set("team", DEFAULT_TEAM)
        return _normalize(DEFAULT_TEAM)
    if _legacy_file_team():
        settings.set("team", DEFAULT_TEAM)
        return _normalize(DEFAULT_TEAM)
    return _normalize(DEFAULT_TEAM)


def save_team(members: list[dict]) -> int:
    cleaned = _normalize(members)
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
