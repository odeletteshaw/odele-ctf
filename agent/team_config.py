"""Pure team defaults and normalization. No settings, filesystem or database access."""

import re
from copy import deepcopy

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

# 16 岗中的专业技术岗位（A07–A11）落在五个现有方向专家上；其余方向专家（forensics/ai/
# cloud/blockchain/ics/iot）是解题引擎的扩展方向，不在 16 岗内，center/a_code 留空。
EXPERT_POST = {
    "web": ("专业技术", "A07"),
    "pwn": ("专业技术", "A08"),
    "reverse": ("专业技术", "A09"),
    "crypto": ("专业技术", "A10"),
    "misc": ("专业技术", "A11"),
}

DEFAULT_TEAM = [
    {"id": "lead", "role": "lead", "kind": "lead", "name": "团队长", "directions": [],
     "center": "指挥调度", "a_code": "A01",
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
         "center": EXPERT_POST.get(direction, ("", ""))[0],
         "a_code": EXPERT_POST.get(direction, ("", ""))[1],
         "skills": ["common-method", "exploit-dev-loop", f"tag:{direction}"],
         "description": f"{DIRECTION_LABELS[direction]} 方向渗透测试开发工程师，完整开发链：静态分析 → "
                        "寻找注入链 → 编写 exp 程序 → 本地验证 → 打目标 → 读输出调试迭代 → 拿 flag → 留复盘素材"}
        for direction in DEFAULT_EXPERT_DIRECTIONS
    ],
    {"id": "knowledge-harvester", "role": "worker", "kind": "harvest",
     "name": "知识收割员", "directions": [],
     "center": "质量与知识", "a_code": "A15",
     "skills": ["harvest-method"],
     "description": "从本次解题中沉淀此前未覆盖的可复用教训写入记忆系统（recall_lesson 查重、"
                    "harvest_lesson 写入，signal/action/pitfall 三字段）；已有覆盖则跳过，"
                    "一题最多 2 条新教训，避免记忆冗杂"},
    {"id": "reporter", "role": "worker", "kind": "reporter", "name": "报告收集员",
     "directions": [], "center": "质量与知识", "a_code": "A16", "skills": ["reporter-method"],
     "description": "整理题解与团队复盘：分工、关键发现、利用链、成败原因"},
    {"id": "ctf2", "role": "worker", "kind": "ctf2", "name": "CTF2 平台", "directions": [],
     "skills": [],
     "description": "CTF2 平台操作角色：whoami 查身份/配额、next_challenges 拿题、"
                    "start_environment 开环境、submit_flag 提交 flag，只用 MCP 工具不碰解题"},
    {"id": "triager", "role": "worker", "kind": "triager", "name": "题目研判员", "directions": [],
     "center": "信息研究", "a_code": "A04", "skills": ["hello-ctf-skill", "hello-ctf-taxonomy"],
     "description": "规划前必跑：研判题面产出类型化「题目卡」，标注题型方向、难度初评与不确定度"},
    {"id": "researcher", "role": "worker", "kind": "researcher", "name": "资料研究员",
     "directions": [], "center": "信息研究", "a_code": "A05", "skills": ["tag:hello-ctf"],
     "description": "用 search_role_skill/search_knowledge 查本地资料，交付带出处摘要；缺资料登记知识缺口"},
    {"id": "osint", "role": "worker", "kind": "osint", "name": "OSINT 分析员", "directions": [],
     "center": "信息研究", "a_code": "A06", "skills": ["common-method"],
     "description": "图文/地图/时间线核验；低优先，仅在会诊/主辅模式按需派"},
    {"id": "programmer", "role": "worker", "kind": "programmer", "name": "通用编程员",
     "directions": [], "center": "技术保障", "a_code": "A12", "skills": ["common-method"],
     "description": "主辅协作助手：数据处理/格式转换/统计/结果表达；不得审核自己产出"},
    {"id": "reviewer", "role": "worker", "kind": "reviewer", "name": "独立审核员", "directions": [],
     "center": "质量与知识", "a_code": "A14", "skills": ["common-method"],
     "description": "提交/采用前必跑的独立审核闸门：复核候选 flag 与证据链，产出「审核单」"
                    "（通过/退回/待确认 + 逐项原因），只收工具原样打印的可信候选，不重新打目标"},
]

LEAD_ROLE = "lead"
WORKER_ROLE = "worker"
VALID_ROLES = {LEAD_ROLE, WORKER_ROLE}
VALID_KINDS = {"lead", "recon", "expert", "explorer", "reporter", "custom", "worker", "harvest", "ctf2",
               "triager", "researcher", "osint", "programmer", "reviewer"}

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


def normalize_team(members: list) -> list[dict]:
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
            "center": str(m.get("center") or ""),
            "a_code": str(m.get("a_code") or ""),
        })
    return cleaned



def default_team() -> list[dict]:
    """Return a fresh roster without consulting the user's saved team."""
    return normalize_team(DEFAULT_TEAM)


def team_for_category(team: list[dict] | None, category: str) -> list[dict]:
    """Project a saved roster onto one task, without modifying the saved bindings."""
    if not category:
        raise ValueError("a team task requires a category")
    selected = []
    for member in team or []:
        directions = member.get("directions") or []
        if isinstance(directions, str):
            directions = [directions]
        if directions and category not in directions:
            continue
        selected.append(dict(deepcopy(member), directions=[category] if directions else []))
    return selected
