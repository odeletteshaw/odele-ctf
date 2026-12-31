"""Offline test of the role team (no API key): fake lead + fake chat.

Covers: a flag the user hands over via ask_user is a hint, never a result or a
submission candidate; the lead re-plans after recon (adding a second eligible expert);
the harvester runs after a solve; joined-fragment prose is not a flag.
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from types import SimpleNamespace as NS
import agent.team as T
from agent.loop import Tool, flag_candidates

FLAG = "DASCTF{d91c2bd2d78dfc928169f1f35c88c1a2}"
assert flag_candidates("DASCTF{d91c2bd2d78dfc9` + `28169f1f35c88c1a2}") == [], "junk kept"
assert flag_candidates("DASCTF{d91c2bd2d78dfc9 + 28169f1f35c88c1a2}") == []
assert flag_candidates("flag{and 1=1}") == ["flag{and 1=1}"]

def msg(text=None, calls=None):
    tc = [NS(id=f"c{i}", function=NS(name=n, arguments=json.dumps(a))) for i, (n, a) in enumerate(calls or [])]
    return NS(content=text, tool_calls=tc or None)

def run(reverse_reproduces):
    plans = []
    def complete(system, user, model=None):
        # A04 triage runs before the lead plan; answer it by inspecting the system
        # prompt (never consumes the plan index).
        if "题目研判" in system or "A04" in system:
            return '{"primary":"web","candidates":["web"],"difficulty":"中","missing":"无","notes":""}'
        # A14 review runs at 收尾; answer it by inspecting the system prompt.
        if "审核" in system or "Reviewer" in system or "A14" in system or "独立审核" in system:
            return '{"verdict":"pass","reasons":[],"flags":[]}'
        plans.append(user)
        if len(plans) == 1:
            return '{"summary":"s","nodes":[{"id":"n1","role":"recon","task":"recon"},{"id":"n2","role":"expert-web","task":"web","depends_on":["n1"]},{"id":"h","role":"harvest","task":"x"}]}'
        if len(plans) == 2:  # after recon
            return '{"summary":"web+reverse","mode":"parallel","nodes":[{"id":"n1","role":"expert-web","task":"web","depends_on":["n1"]},{"id":"n3","role":"expert-reverse","task":"deobfuscate JS","depends_on":["n1"]}]}'
        return '{"summary":"none","nodes":[]}'
    state = {}
    def chat_fn(model=None):
        def chat(messages, tools):
            system = messages[0]["content"]; n = sum(1 for m in messages if m["role"] == "assistant")
            if "信息收集员" in system:
                return msg("前端 JS 混淆在 /src/views/Player.js")
            if "Web 专家" in system:
                if n == 0: return msg(calls=[("ask_user", {"question": "TLS blocked"})])
                return msg(f"The user's response resolved it: {FLAG}")
            if "Reverse 专家" in system:
                if n == 0: return msg(calls=[("fetch_and_decode", {})])
                return msg(f"decoded: {FLAG}")
            if "知识收割员" in system:
                state["harvest"] = True; return msg("已有覆盖，跳过")
            if "报告收集员" in system:
                return msg("# 题解：x\n## 1. 题目与目标\n...\n## 2. 侦察与发现\n...\n## 3. 利用步骤\n...\n## 4. 关键证据\n...\n## 5. 结论与 flag\n" + ("x" * 150))
            return msg("?")
        return chat
    T.complete = complete; T.chat_fn = chat_fn
    out = "flag hidden" if not reverse_reproduces else f"FLAG: {FLAG}"
    tools = [Tool("fetch_and_decode", "d", {"type": "object", "properties": {}}, lambda a: out)]
    team = [{"id": "lead", "role": "lead", "name": "团队长"},
            {"id": "recon", "role": "worker", "kind": "recon", "name": "信息收集员"},
            {"id": "expert-web", "role": "worker", "kind": "expert", "name": "Web 专家", "directions": ["web"]},
            {"id": "expert-reverse", "role": "worker", "kind": "expert", "name": "Reverse 专家", "directions": ["reverse", "web"]},
            {"id": "harvest", "role": "worker", "kind": "harvest", "name": "知识收割员"},
            {"id": "reporter", "role": "worker", "kind": "reporter", "name": "报告收集员"}]
    events = []
    o = T.run_team(tools, "sys", "百万富翁", team=team, category="web", on_event=events.append,
                   ask_user=lambda q: f"题解……flag 是 {FLAG}")
    nodes = [e["node"] for e in events if e.get("type") == "role" and e["status"] == "start"]
    nudges = [e["text"] for e in events if e.get("type") == "guidance"]
    return o, nodes, nudges, state, len(plans)

o, nodes, nudges, state, nplans = run(False)
print("A nodes", nodes, "plans", nplans); print("A nudges", nudges)
print("A flag", o.result.flag, "cands", o.flags, "harvest", state.get("harvest"))
assert o.result.flag is None and o.flags == [], "user flag leaked"
assert "n3" in nodes and state.get("harvest"), "reverse expert / harvest missing"

o, nodes, nudges, state, nplans = run(True)
print("B nodes", nodes, "flag", o.result.flag, "cands", o.flags, "harvest", state.get("harvest"))
assert o.result.flag == FLAG and o.flags == [FLAG] and state.get("harvest")
print("PASS offline team test")


# ---- v2: explorer stage + report_finding interruption -----------------------
def _default_team():
    from agent.team_config import default_team
    return default_team()


def _run_with(team, plans_fn, chat_logic, tools=None):
    plans = []
    def complete(system, user, model=None):
        # A04 triage runs before the lead plan; answer it by inspecting the system
        # prompt (never consumes the plan index).
        if "题目研判" in system or "A04" in system:
            return '{"primary":"web","candidates":["web"],"difficulty":"中","missing":"无","notes":""}'
        # A14 review runs at 收尾; answer it by inspecting the system prompt.
        if "审核" in system or "Reviewer" in system or "A14" in system or "独立审核" in system:
            return '{"verdict":"pass","reasons":[],"flags":[]}'
        plans.append(user)
        return plans_fn(len(plans))
    def chat_fn(model=None):
        def chat(messages, schemas):
            return chat_logic(messages[0]["content"])
        return chat
    T.complete = complete
    T.chat_fn = chat_fn
    events = []
    o = T.run_team(tools or [Tool("run_python", "d", {"type": "object", "properties": {}},
                                  lambda a: "out")],
                   "sys", "题目", team=team, category="web",
                   on_event=events.append, max_turns=3)
    return o, events, plans


def test_explorer_stage():
    def plans_fn(n):
        if n == 1:
            return '{"summary":"先侦察","nodes":[{"id":"n1","role":"recon-web","task":"侦察"}]}'
        if n == 2:
            return '{"summary":"派专家","nodes":[{"id":"n2","role":"expert-web","task":"解"}]}'
        return '{"summary":"none","nodes":[]}'
    def chat_logic(system):
        if "探索者" in system:
            return msg("假设：/api.php score 疑似 SQLi（高，建议 expert-web）")
        if "Web 解题专家" in system:
            return msg("解得 " + FLAG)
        if "侦察员" in system:
            return msg("发现 score 字段")
        return msg("done")
    o, events, plans = _run_with(_default_team(), plans_fn, chat_logic)
    nodes = [e["node"] for e in events if e.get("type") == "role" and e["status"] == "start"]
    assert "explore" in nodes, f"explorer not scheduled: {nodes}"
    assert o.result.flag == FLAG
    assert any("探索者" in p or "假设" in p for p in plans), "explorer hypothesis not in replan prior"
    print("PASS explorer stage", nodes)


def test_report_finding_interrupt():
    def plans_fn(n):
        if n == 1:
            return '{"summary":"派web专家","nodes":[{"id":"n1","role":"expert-web","task":"解"}]}'
        if n == 2:
            return '{"summary":"改派reverse","nodes":[{"id":"n2","role":"expert-reverse","task":"逆向"}]}'
        return '{"summary":"none","nodes":[]}'
    def chat_logic(system):
        if "Web 解题专家" in system:
            return msg(None, calls=[("report_finding",
                                     {"finding": "这是前端 JS 混淆逆向题",
                                      "evidence": "app.js 被 obfuscator.io 混淆"})])
        if "Reverse 解题专家" in system:
            return msg("解得 " + FLAG)
        return msg("done")
    team = _default_team()
    # This test exercises interruption with an explicitly shared member.
    next(m for m in team if m["id"] == "expert-reverse")["directions"].append("web")
    o, events, plans = _run_with(team, plans_fn, chat_logic)
    interrupted = any(e.get("status") == "interrupted" for e in events if e.get("type") == "role")
    findings = [e for e in events if e.get("type") == "finding"]
    assert interrupted, "expert not interrupted"
    assert findings, "no finding emitted"
    assert o.result.flag == FLAG
    print("PASS report_finding interrupt", [f.get("text") for f in findings])


test_explorer_stage()
test_report_finding_interrupt()


def test_triage_before_plan():
    seen = {"first": None}
    plans = []
    def complete(system, user, model=None):
        if seen["first"] is None:
            seen["first"] = system
        if "题目研判" in system or "A04" in system:
            return ('{"primary":"web","candidates":["web","misc"],'
                    '"difficulty":"中","missing":"源码","notes":"疑似 SQLi"}')
        if "审核" in system or "Reviewer" in system or "A14" in system or "独立审核" in system:
            return '{"verdict":"pass","reasons":[],"flags":[]}'
        plans.append(user)
        if len(plans) == 1:
            return '{"summary":"派专家","nodes":[{"id":"n1","role":"expert-web","task":"解"}]}'
        return '{"summary":"none","nodes":[]}'
    def chat_fn(model=None):
        def chat(messages, schemas):
            system = messages[0]["content"]
            if "Web 解题专家" in system:
                return msg("解得 " + FLAG)
            return msg("done")
        return chat
    T.complete = complete
    T.chat_fn = chat_fn
    events = []
    o = T.run_team([Tool("run_python", "d", {"type": "object", "properties": {}},
                         lambda a: "out")],
                   "sys", "题目", team=_default_team(), category="web",
                   on_event=events.append, max_turns=3)
    # 1) 第 1 次 complete() 是题目研判调用
    assert "A04" in (seen["first"] or "") and "题目研判" in (seen["first"] or ""), \
        f"triage not the first complete call: {seen['first']!r}"
    # 2) triage start 先于 plan start
    starts = [e for e in events if e.get("type") == "role" and e.get("status") == "start"]
    triage_i = next(i for i, e in enumerate(starts) if e.get("node") == "triage")
    plan_i = next(i for i, e in enumerate(starts) if e.get("node") == "plan")
    assert triage_i < plan_i, "triage did not start before plan"
    # 3) lead 的 plan 调用 user 含 A04 题目卡
    assert any("A04 题目卡" in p for p in plans), "lead plan user missing A04 题目卡"
    assert o.result.flag == FLAG
    print("PASS triage before plan", [e.get("node") for e in starts])


test_triage_before_plan()


# ---- v3: A14 独立审核闸门 -------------------------------------------------
_REVIEW_MARKERS = ("审核", "Reviewer", "A14", "独立审核")


def _run_review_test(review_fn, ask_user=None):
    """Drive run_team with a reviewer that answers via review_fn(1-based index)."""
    plans = []
    reviews = []

    def complete(system, user, model=None):
        if "题目研判" in system or "A04" in system:
            return '{"primary":"web","candidates":["web"],"difficulty":"中","missing":"无","notes":""}'
        if any(m in system for m in _REVIEW_MARKERS):
            reviews.append(user)
            return review_fn(len(reviews))
        plans.append(user)
        if len(plans) == 1:
            return '{"summary":"派专家","nodes":[{"id":"n1","role":"expert-web","task":"解"}]}'
        return '{"summary":"none","nodes":[]}'

    def chat_fn(model=None):
        def chat(messages, schemas):
            system = messages[0]["content"]
            if "Web 解题专家" in system:
                return msg("解得 " + FLAG)
            return msg("done")
        return chat

    T.complete = complete
    T.chat_fn = chat_fn
    events = []
    o = T.run_team([Tool("run_python", "d", {"type": "object", "properties": {}}, lambda a: "out")],
                   "sys", "题目", team=_default_team(), category="web",
                   on_event=events.append, max_turns=3, ask_user=ask_user)
    return o, events, reviews


def test_review_gate():
    o, events, reviews = _run_review_test(
        lambda n: '{"verdict":"pass","reasons":["证据充分"],"flags":["%s"]}' % FLAG)
    review_events = [e for e in events if e.get("type") == "review"]
    assert review_events, "no review event emitted"
    assert review_events[-1].get("verdict") == "pass", f"review not pass: {review_events}"
    assert reviews, "reviewer never called"
    print("PASS review gate", [e.get("verdict") for e in review_events])


def test_review_return_twice_escalates():
    asks = []
    o, events, reviews = _run_review_test(
        lambda n: '{"verdict":"return","reasons":["证据不足"],"needs":"补证据","flags":[]}',
        ask_user=lambda q: asks.append(q) or "No reply")
    assert len(reviews) == 2, f"expected exactly 2 review calls, got {len(reviews)}"
    takeover = [e for e in events if e.get("type") == "message" and e.get("kind") == "help"]
    assert takeover, "no human-takeover message after two returns"
    print("PASS review return twice escalates", len(reviews), [e.get("text") for e in takeover])


def test_review_author_not_self():
    events = []
    verdict = T._run_review(user="题目", category="web",
                            outputs={"n1": "解得 " + FLAG}, traces={"n1": []},
                            trusted_flags={FLAG}, model=None, on_event=events.append,
                            owner_kind="reviewer")
    assert verdict.verdict == "pending", f"expected pending, got {verdict.verdict}"
    emitted = events[-1] if events else {}
    assert emitted.get("type") == "review" and emitted.get("verdict") == "pending", \
        f"no pending review event: {events}"
    assert any("待复核" in str(r) for r in verdict.reasons), f"no 待复核 marker: {verdict.reasons}"
    print("PASS review author not self", verdict.verdict)


test_review_gate()
test_review_return_twice_escalates()
test_review_author_not_self()


# ---- v4: 单一主责 + 协作模式路由 + 支持角色接线 -----------------------------
def test_single_owner_rejects_parallel():
    team = _default_team()
    by_id = {m["id"]: m for m in team}
    raw = [{"id": "n1", "role": "expert-web", "task": "web"},
           {"id": "n2", "role": "expert-reverse", "task": "reverse"}]
    # 两个 expert 无 mode → 单一主责兜底：收敛为只保留第一个专家（不再整份丢弃，
    # 否则专家阶段根本不执行）。带 mode 的 plan 仍由 _validate_owner 把关。
    nodes = T._clean_nodes(raw, team)
    expert_kept = [n for n in nodes if by_id[n["role"]]["kind"] == "expert"]
    assert len(expert_kept) == 1, f"should coalesce to one expert: {nodes}"
    assert expert_kept[0]["role"] == "expert-web"
    # _validate_owner 产出错误文案
    err = T._validate_owner([
        {"id": "n1", "role": "expert-web"},
        {"id": "n2", "role": "expert-reverse"},
    ], by_id)
    assert err and "mode" in err, f"no error text: {err!r}"
    print("PASS single owner coalesces to one expert", err)


def test_mode_parallel_allows_two():
    team = _default_team()
    by_id = {m["id"]: m for m in team}
    raw = [{"id": "n1", "role": "expert-web", "task": "web"},
           {"id": "n2", "role": "expert-reverse", "task": "reverse"}]
    nodes = T._clean_nodes(raw, team, mode="parallel")
    expert_kept = [n for n in nodes if by_id[n["role"]]["kind"] == "expert"]
    assert len(expert_kept) == 2, f"mode=parallel should keep two experts: {nodes}"
    print("PASS mode parallel allows two", [n["role"] for n in nodes])


def test_lead_system_documents_mode():
    # 团队长提示词必须教它声明 mode，否则多专家计划会被单一主责校验裁掉、
    # 专家阶段根本不执行（ikun 打题的根因）。
    assert "mode" in T.LEAD_SYSTEM and "parallel" in T.LEAD_SYSTEM, \
        "LEAD_SYSTEM must teach the lead to declare mode for multi-expert plans"
    # 简单题要直接派专家开解，不先派侦察员/探索者（ikun 打题「步骤搞复杂了」的收敛）。
    assert "难度" in T.LEAD_SYSTEM and "侦察与利用合一" in T.LEAD_SYSTEM, \
        "LEAD_SYSTEM must teach the lead to skip recon/explore for simple challenges"
    print("PASS lead system documents mode")


def test_expert_receives_recon_facts_without_depends_on():
    # 团队长漏设 depends_on 时，专家节点仍要拿到前序侦察事实基线，否则并行专家
    # 各自从零重跑侦察（ikun 打题观察到的「三条并行线各自重侦察」）。
    plans = []
    captured = {}
    def complete(system, user, model=None):
        if "题目研判" in system or "A04" in system:
            return '{"primary":"web","candidates":["web"],"difficulty":"中","missing":"无","notes":""}'
        if "审核" in system or "Reviewer" in system or "A14" in system or "独立审核" in system:
            return '{"verdict":"pass","reasons":[],"flags":[]}'
        plans.append(user)
        if len(plans) == 1:
            return '{"summary":"先侦察","nodes":[{"id":"n1","role":"recon-web","task":"侦察"}]}'
        if len(plans) == 2:
            return '{"summary":"派专家","nodes":[{"id":"n2","role":"expert-web","task":"解"}]}'
        return '{"summary":"none","nodes":[]}'
    def chat_fn(model=None):
        def chat(messages, schemas):
            system = messages[0]["content"]
            if "侦察员" in system:
                return msg("发现 score 字段疑似 SQLi")
            if "Web 解题专家" in system:
                captured["expert_user"] = messages[1]["content"] if len(messages) > 1 else ""
                return msg("解得 " + FLAG)
            return msg("done")
        return chat
    T.complete = complete
    T.chat_fn = chat_fn
    events = []
    o = T.run_team([Tool("run_python", "d", {"type": "object", "properties": {}},
                         lambda a: "out")],
                   "sys", "题目", team=_default_team(), category="web",
                   on_event=events.append, max_turns=3)
    assert o.result.flag == FLAG
    assert "发现 score 字段" in captured.get("expert_user", ""), \
        f"expert context missing recon facts: {captured.get('expert_user', '')[:400]!r}"
    print("PASS expert receives recon facts without depends_on")



def test_mode_for_router():
    from agent.stages import Facts
    facts = Facts(recon=False, available=frozenset(), results=(), attachments=0,
                  candidates=0, confirmed=False)
    card = T.TriagCard(primary="web", candidates=["web", "misc"], difficulty="中")
    assert T.mode_for(facts, card) == "parallel"   # candidates>=2
    certain = T.TriagCard(primary="web", candidates=[], difficulty="中")
    assert T.mode_for(facts, certain) == "single"
    hard = T.TriagCard(primary="web", candidates=[], difficulty="高")
    assert T.mode_for(facts, hard) == "parallel"   # difficulty 高
    missing = T.TriagCard(primary="web", candidates=[], difficulty="中", missing="源码")
    assert T.mode_for(facts, missing) == "primary_assist"   # 缺资料 → 主辅
    with_attach = Facts(recon=False, available=frozenset(), results=(), attachments=2,
                        candidates=0, confirmed=False)
    assert T.mode_for(with_attach, certain) == "primary_assist"   # 有附件 → 主辅
    print("PASS mode_for router")


def test_exception_table():
    # 手册 5.6 异常表 → 确定性 route action（不调模型）。
    table = {
        "wrong_direction": "retriage",
        "missing_material": "pause",
        "repeat_return": "consult",
        "interrupted": "pause",
        "suspicious_attachment": "human",
    }
    for kind, want in table.items():
        assert T._handle_exception(kind, {"kind": kind}) == want, kind
    # 未知异常兜底 pause（停止派发，待真人），不静默也不乱路由。
    assert T._handle_exception("unknown", {}) == "pause"
    print("PASS exception table", table)


def test_support_roles_wired():
    from unittest.mock import patch
    team = _default_team()
    by_id = {m["id"]: m for m in team}
    captured = {}

    def fake_run_loop(chat, tools, system, user, max_turns, **kwargs):
        captured["tools"] = [t.name for t in tools]
        return ("", 0)

    for role_id, wants in (("researcher", ("search_role_skill", "search_knowledge")),
                           ("programmer", ("run_python",)),
                           ("osint", ("run_python", "search_role_skill"))):
        member = by_id[role_id]
        node = {"id": "n", "role": role_id, "task": "t",
                "depends_on": [], "needs_approval": False}
        with patch.object(T, "run_loop", side_effect=fake_run_loop), \
             patch.object(T, "chat_fn", return_value=lambda *a, **k: None):
            T._run_node([], "sys", "user", category="web", member=member, node=node,
                        context_text="", plan_summary="", model=None, max_turns=3,
                        on_event=None, guidance=None, flag_pattern=None, diagnostic=None,
                        ask_user=lambda q: "No reply", should_stop=None, ctf2_token=None)
        for want in wants:
            assert want in captured["tools"], f"{role_id}: {want} not in {captured['tools']}"
        assert "ask_user" in captured["tools"], f"{role_id} missing ask_user"
    print("PASS support roles wired", captured["tools"])


test_single_owner_rejects_parallel()
test_mode_parallel_allows_two()
test_lead_system_documents_mode()
test_expert_receives_recon_facts_without_depends_on()
test_mode_for_router()
test_exception_table()
test_support_roles_wired()


# ---- v5: 团队编排固定本地题回归 harness ------------------------------------
# 挑一小撮本地题（web/misc 各 3 道）用脚本化假模型驱动 run_team 走完整编排
# （triage → plan → expert → review → harvest/report），断言结果 flag 与已知 flag 一致。
# crypto 不纳入：其 workflow 暴露 verify_session，run_team 直接短路到已知答案校验，
# 根本不进团队编排。解不出的方向留作能力边界，不进断言。
_BENCH_FLAG = "flag{team_bench_fixed_0123456789abcdef0123}"

_BENCH_DIRECTION_LABEL = {"web": "Web", "misc": "Misc"}


def _bench_cases():
    """固定本地题单：web 走 registry.py，misc 走 local.py（crypto 无 local.py 且不编排）。"""
    from agent.categories.web.registry import CHALLENGES as WEB
    from agent.categories.misc.local import CHALLENGES as MISC
    cases = []
    for name in ("sqli_login", "cmdi", "ssrf"):
        cases.append(("web", name, WEB[name].DESCRIPTION))
    for name in ("brainfuck", "morse", "xor_sequence"):
        cases.append(("misc", name, MISC[name].DESCRIPTION))
    return cases


def _run_bench_case(category, description):
    """Drive run_team once with a scripted lead/triage/review + a flag-returning expert."""
    from agent.team_config import default_team
    label = _BENCH_DIRECTION_LABEL[category]
    plans = []

    def complete(system, user, model=None):
        # A04 题目研判在规划前必跑：按方向给一张确定的题目卡。
        if "题目研判" in system or "A04" in system:
            return ('{"primary":"%s","candidates":["%s"],"difficulty":"中","missing":"无","notes":""}'
                    % (category, category))
        # A14 独立审核在收尾必跑：一律放行，让主责产出的 flag 走完提交前闸门。
        if "审核" in system or "Reviewer" in system or "A14" in system or "独立审核" in system:
            return '{"verdict":"pass","reasons":[],"flags":[]}'
        plans.append(user)
        if len(plans) == 1:
            return ('{"summary":"派%s专家","nodes":[{"id":"n1","role":"expert-%s","task":"解"}]}'
                    % (label, category))
        return '{"summary":"none","nodes":[]}'

    def chat_fn(model=None):
        def chat(messages, schemas):
            system = messages[0]["content"]
            if f"{label} 解题专家" in system:
                return msg("解得 " + _BENCH_FLAG)
            return msg("done")
        return chat

    T.complete = complete
    T.chat_fn = chat_fn
    events = []
    o = T.run_team([Tool("run_python", "d", {"type": "object", "properties": {}},
                         lambda a: "out")],
                   "sys", description, team=default_team(), category=category,
                   on_event=events.append, max_turns=3)
    return o, events, plans


def run_fixed_benchmark():
    """回归结果 {name: passed}；打印每道结果供肉眼判断明显回归。"""
    results = {}
    for category, name, description in _bench_cases():
        o, _events, _plans = _run_bench_case(category, description)
        passed = o.result.flag == _BENCH_FLAG
        results[name] = passed
        print(f"bench {category}/{name}: {'PASS' if passed else 'FAIL'} (flag={o.result.flag!r})")
    return results


def test_fixed_benchmark_all_pass():
    results = run_fixed_benchmark()
    failed = [name for name, passed in results.items() if not passed]
    assert not failed, f"benchmark regression on: {failed}"
    print("PASS fixed benchmark", results)


test_fixed_benchmark_all_pass()
