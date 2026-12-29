# 团队编排重构 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 把现有「lead 一把抓 + 专家并行 + 找到即提交」的团队编排，重构为手册的 16 岗位/5 中心纪律化模型（单一主责、作者≠审核者、独立审核闸门、类型化交接单、五种协作模式、异常处理、提交闸门），同时保留解题引擎与 ctf2 无人值守。

**Architecture:** 保留 `agent/team.py` 的 LangGraph `run_team` 引擎，在其上做五处加法：名册重写（`team_config.py` 加 `center`/`a_code` + 新 kind）、类型化 `Handoff` 取代拼字符串的 `context_text`、A04 题目研判作规划前必跑节点、A14 独立审核作提交前必跑闸门、确定性 mode 路由与异常处理替换硬编码阶段。提交闸门落在 `backend/worker.py` + `backend/controller.py`。

**Tech Stack:** Python 3（dataclasses / LangGraph）、SQLite、React + MUI 前端、unittest + 脚本化离线测试（无 API key）。

**Spec:** [docs/superpowers/specs/2026-12-29-team-refactor-design.md](../specs/2026-12-29-team-refactor-design.md)

## Global Constraints

- 保留 LangGraph 引擎与 `run_team` 入口；`run_team_legacy` 可不动。
- 依赖方向不变：`backend → agent`，`agent` 不 import `backend`。
- 默认模型 DeepSeek；新增角色/节点要控制 token 成本——A03 协调、A13 环境**不设 LLM 角色**（由引擎/`taskbuilder` 承担）。
- 事件协议与前端消费方向后兼容：新增事件 `review` / `adopt` 不破坏现有事件字典。
- ctf2 平台打题（autosolve）保持无人值守提交；A14 审核必跑，但退回后**最多修订 2 轮**，之后 fail-open 仅提交 `trusted_flags`。
- 非 ctf2 入口：仅当会话存在对外提交目标才在 A14 通过后暂停等真人「采用」，纯离线手动不设闸门。
- 不碰沙箱、工具、技能库检索、记忆系统、本地评测 harness。
- 提交信息用 conventional commits（如 `refactor(team): ...`），结尾带 `Co-Authored-By: Claude Code <noreply@anthropic.com>`。

## Review Focus

1. **A14 退回把正确 flag 丢掉**（autosolve 路径）。期望：autosolve 中 A14 退回不 fail-closed，最终仍按顺序提交 `trusted_flags`。→ Task 6。
2. **作者=审核者自我审核被绕过**。期望：owner 与 reviewer 同 kind 时回退「待复核」并通知真人。→ Task 4。
3. **单一主责被并行专家破坏**。期望：lead 计划含 >1 个 expert 节点且未显式声明 `mode ∈ {parallel, consult}` 时被拒绝/合并。→ Task 5。
4. **退回无限循环**。期望：同一原因第二次退回转会诊、无新证据转人工，不无限重审。→ Task 4。
5. **用户给的 flag 被「采用」闸门误采**。期望：采用闸门只收 `trusted_flags`（工具原样打印），不收仅出现在用户文本里的 flag。→ Task 6。

---

### Task 1: 名册 schema —— `center`/`a_code` + 新 kind

**Files:**
- Modify: `agent/team_config.py`
- Test: `agent/test_team_config.py`

**Interfaces:**
- Consumes: 现有 `DEFAULT_TEAM` / `normalize_team` / `VALID_KINDS`。
- Produces: 每个角色 dict 可选字段 `center: str`（五中心名：`指挥调度`/`信息研究`/`专业技术`/`技术保障`/`质量与知识`）、`a_code: str`（`A01`–`A16`，引擎职责岗不设）。`VALID_KINDS` 新增 `{"triager","researcher","osint","programmer","reviewer"}`。`DEFAULT_TEAM` 新增 5 个默认角色：`triager`(A04)、`researcher`(A05)、`osint`(A06)、`programmer`(A12)、`reviewer`(A14)——全部 `role="worker"`、`directions=[]`、`skills` 先留空（后续任务补）。A03/A13 不新增角色。

- [ ] **Step 1: 写失败测试**

`agent/test_team_config.py` 新增 `TeamConfigTest.test_new_kinds_and_centers`：断言 `"triager" in VALID_KINDS`；`default_team()` 含 id 为 `triager`/`reviewer`/`programmer`/`researcher`/`osint` 的角色；`normalize_team([{"id":"t","role":"worker","kind":"triager","center":"信息研究","a_code":"A04","skills":[]}])` 保留 `center`/`a_code` 字段；不传 `center`/`a_code` 的角色该两字段为 `""`。

- [ ] **Step 2: 运行确认失败**

Run: `.venv/bin/python -m unittest agent.test_team_config -v`
Expected: FAIL（`VALID_KINDS` 无新 kind / 无新默认角色）。

- [ ] **Step 3: 实现**

`team_config.py`：`VALID_KINDS` 加五个新 kind；`normalize_team` 的清理字典里加 `"center": str(m.get("center") or ""), "a_code": str(m.get("a_code") or "")`；`DEFAULT_TEAM` 列表追加 5 个新默认角色（`description` 从设计文档 5.1 的表照抄一句话，`skills` 先 `[]`）。

- [ ] **Step 4: 运行确认通过**

Run: `.venv/bin/python -m unittest agent.test_team_config -v`
Expected: PASS。

- [ ] **Step 5: Commit**

```bash
git add agent/team_config.py agent/test_team_config.py
git commit -m "refactor(team): 名册加 center/a_code 与新 kind（triager/reviewer/programmer/researcher/osint）"
```

### Task 2: 类型化交接单 `Handoff`

**Files:**
- Create: `agent/handoff.py`
- Test: `agent/test_handoff.py`

**Interfaces:**
- Consumes: 无（纯数据结构）。
- Produces:
  - `Handoff` dataclass，字段（全 `str`，默认 `""`）：`challenge, status, sender, receiver, question, materials, confirmed, assumptions, done, acceptance, deadline, next_check`。
  - `Handoff.to_context() -> str`：把非空字段渲染成 `### <字段>\\n<值>` 的文本（供下游 prompt 用，等价旧 `context_text`）。
  - `handoff_for(kind: str, output: dict) -> Handoff`：按角色 kind 从 JSON 输出取字段填充（expert→`confirmed/done/question`，recon→`confirmed/assumptions`，triager→`challenge/question/assumptions`，reviewer→`acceptance/done`；取不到的字段留空）。

- [ ] **Step 1: 写失败测试**

`agent/test_handoff.py`：`test_to_context_skips_empty` 断言 `Handoff(done="x").to_context()` 只含 `done` 段、不含空字段标题；`test_handoff_for_expert` 断言 `handoff_for("expert", {"summary":"s","flag":"f","evidence":"e"})` 的 `done` 含 `s`、`confirmed` 含 `e`；`test_roundtrip` 断言构造→`to_context` 不含异常。

- [ ] **Step 2: 运行确认失败**

Run: `.venv/bin/python -m unittest agent.test_handoff -v`
Expected: FAIL（模块不存在）。

- [ ] **Step 3: 实现**

`agent/handoff.py`：`Handoff` 用 `@dataclass`；`to_context` 遍历 `__dataclass_fields__` 只渲染非空；`handoff_for` 用 kind→字段映射表实现。

- [ ] **Step 4: 运行确认通过**

Run: `.venv/bin/python -m unittest agent.test_handoff -v`
Expected: PASS。

- [ ] **Step 5: Commit**

```bash
git add agent/handoff.py agent/test_handoff.py
git commit -m "feat(team): 类型化交接单 Handoff（12 字段 + to_context + handoff_for）"
```

### Task 3: A04 题目研判 —— 规划前必跑节点

**Files:**
- Modify: `agent/team.py`、`agent/team_config.py`（给 `triager` 补 `skills` 与 `description`）
- Test: `agent/test_team_offline.py`（新增函数）

**Interfaces:**
- Consumes: `agent/team.py` 的 `complete`、`role_event`、`challenge_info`/`user`；`agent/handoff.py`。
- Produces:
  - `TriagCard` dataclass（`primary: str, candidates: list[str], difficulty: str, missing: str, notes: str`）。
  - `_run_triage(*, user: str, challenge_info: str, category: str, model, on_event) -> TriagCard`：单次 `complete()` 调用产出 JSON，解析成 `TriagCard`（解析失败兜底 `primary=category`）。
  - `run_team` 在 `lead_plan` 之前调用一次，`role_event(triager, "triage", ...)`，并把题目卡文本并入 `lead_user`（`## A04 题目卡\n...`）。

- [ ] **Step 1: 写失败测试**

`agent/test_team_offline.py` 新增 `test_triage_before_plan()`：`_run_with` 的 fake `complete` 断言**第 1 次调用**的 `system` 含 `A04`/`题目研判`，且返回的 triage JSON 能被解析；断言 `run_team` 的 events 里 `type=="role" and node=="triage" and status=="start"` 先于 `node=="plan"` 出现；断言 lead 的 `plan` 调用 user 里含 `A04 题目卡`。

- [ ] **Step 2: 运行确认失败**

Run: `.venv/bin/python agent/test_team_offline.py`
Expected: FAIL（无 `triage` 事件）。

- [ ] **Step 3: 实现**

`team.py` 新增 `TriagCard` + `_run_triage`；在 `run_team` 的 `lead` 初始计划前插入调用（triager 从 `by_id` 取，缺省时跳过并记一条 message）。`_clean_nodes` 的跳过集合加 `"triager"`（系统调度，非 DAG 节点）。`team_config.py` 给 `triager` 填 `description`。

- [ ] **Step 4: 运行确认通过**

Run: `.venv/bin/python agent/test_team_offline.py`
Expected: 全部 PASS（含原有断言，确认不回归）。

- [ ] **Step 5: Commit**

```bash
git add agent/team.py agent/team_config.py agent/test_team_offline.py
git commit -m "feat(team): A04 题目研判在规划前产出题目卡并并入 lead 计划"
```

### Task 4: A14 独立审核 —— 提交前闸门 + 退回上限

**Files:**
- Modify: `agent/team.py`、`agent/team_config.py`（给 `reviewer` 补 `description`）
- Test: `agent/test_team_offline.py`（新增函数）

**Interfaces:**
- Consumes: `agent/team.py` 的 `complete`、`role_event`、`trusted_flags`/`handed_flags`、`outputs`/`traces`；`agent/handoff.py`。
- Produces:
  - `ReviewVerdict` dataclass（`verdict: str` ∈ `{"pass","return","pending"}`, `reasons: list[str]`, `needs: str`, `flags: list[str]`）。
  - `_run_review(*, user, category, outputs, traces, trusted_flags, model, on_event) -> ReviewVerdict`：单次 `complete()` 调用（可带沙箱 `run_python`，禁网）产出审核单；只接受 `trusted_flags` 内的候选进 `flags`。
  - `run_team` 在 solve 收尾、提交之前调用；`verdict=="return"` 时回主责重跑（带「退回单」上下文），`return_count >= 2` 或 `verdict=="pending"` 时转 `ask_user`/人工。

- [ ] **Step 1: 写失败测试**

`agent/test_team_offline.py` 新增 `test_review_gate()`：fake `complete` 让 reviewer 返回 `{"verdict":"pass","reasons":["证据充分"],"flags":[...]}`，断言 events 里出现 `type=="review"` 且 `verdict=="pass"`；新增 `test_review_return_twice_escalates()`：reviewer 两次返回 `return`，断言第二次后走了 `ask_user`（有 `type=="message"` 的 help/人工接管）且 `return_count` 不无限增长；新增 `test_review_author_not_self()`：当 owner 节点 `kind=="reviewer"`（作者=审核者）时，断言 `_run_review` 产出 `verdict=="pending"` 且 emit 「待复核」标记。

- [ ] **Step 2: 运行确认失败**

Run: `.venv/bin/python agent/test_team_offline.py`
Expected: FAIL（无 `review` 事件）。

- [ ] **Step 3: 实现**

`team.py` 新增 `ReviewVerdict` + `_run_review`；`_clean_nodes` 跳过集合加 `"reviewer"`；收尾处（现有 `finish_platform` 之前）插入审核循环：`pass` → 提交/采用；`return` → 主责重跑并 `return_count += 1`；`return_count>=2` 或 `pending` → `ask_user`。emit `{"type":"review","verdict":...,"reasons":...,"node":"review"}`。

- [ ] **Step 4: 运行确认通过**

Run: `.venv/bin/python agent/test_team_offline.py`
Expected: 全部 PASS。

- [ ] **Step 5: Commit**

```bash
git add agent/team.py agent/team_config.py agent/test_team_offline.py
git commit -m "feat(team): A14 独立审核闸门（pass/return/pending + 退回上限）"
```

### Task 5: 单一主责 + 协作模式路由 + 支持角色接线

**Files:**
- Modify: `agent/team.py`、`agent/team_config.py`（给 researcher/programmer/osint 补 `skills`）
- Test: `agent/test_team_offline.py`（新增函数）、`agent/test_team_config.py`（补角色形状断言）

**Interfaces:**
- Consumes: `agent/team.py` 的 `_clean_nodes`、`node_route`、`_run_node`、`_TeamState`；`agent/tools/knowledge.py` 的 `knowledge_tool`（或 `search_role_skill`）。
- Produces:
  - `_validate_owner(nodes: list[dict], by_id: dict) -> str | None`：若含 >1 个 `kind=="expert"` 节点且计划未带 `mode ∈ {"parallel","consult"}`，返回错误文案；否则 `None`。
  - `mode_for(facts, triag_card, return_count) -> str` ∈ `{"single","primary_assist","parallel","consult","human"}`：按题目卡不确定度（`candidates` 长度 ≥2 或 `difficulty` 高）与退回次数选模式。
  - `_run_node` 新增三个 kind 分支的工具组装：`researcher`（`search_role_skill` + `knowledge_tool` + `ask_tool`，无目标工具）、`programmer`（沙箱 `run_python` + `ask_tool`）、`osint`（沙箱 `run_python` + `search_role_skill` + `ask_tool`）。
  - `_clean_nodes` 末尾调用 `_validate_owner`；`node_route` 用 `mode_for` 决定 `lead_plan` 指令与是否允许并行。

- [ ] **Step 1: 写失败测试**

`agent/test_team_offline.py` 新增 `test_single_owner_rejects_parallel()`：`_clean_nodes` 对「两个 expert 无 mode」的原始 nodes 返回空/被合并，且产生错误文案；新增 `test_mode_parallel_allows_two()`：带 `mode:"parallel"` 时保留两个 expert；新增 `test_support_roles_wired()`：断言 `_run_node` 对 `researcher`/`programmer`/`osint` 三个 kind 组装的工具名分别含 `search_role_skill`/`run_python`/`run_python`。`agent/test_team_config.py` 补 `test_default_role_shape()`：断言三个支持角色及 triager/reviewer 的 `center`/`a_code` 值与 `skills` 非空。

- [ ] **Step 2: 运行确认失败**

Run: `.venv/bin/python agent/test_team_offline.py`
Expected: FAIL。

- [ ] **Step 3: 实现**

`team.py` 实现 `_validate_owner` 与 `mode_for`；`_clean_nodes` 接入校验（计划 JSON 增加可选 `mode` 字段解析）；`node_route` 的「侦察后重规划/升级」分支改用 `mode_for` 的结果决定指令与节点上限。

- [ ] **Step 4: 运行确认通过**

Run: `.venv/bin/python agent/test_team_offline.py`
Expected: 全部 PASS（尤其 `test_explorer_stage`/`test_report_finding_interrupt` 不回归）。

- [ ] **Step 5: Commit**

```bash
git add agent/team.py agent/test_team_offline.py
git commit -m "feat(team): 单一主责校验 + 协作模式路由（single/primary_assist/parallel/consult/human）"
```

### Task 6: 提交闸门（worker + controller）

**Files:**
- Modify: `backend/worker.py`、`backend/controller.py`、`backend/manager.py`（如采用状态需持久化）、`backend/app.py`（新增 `POST /sessions/{id}/adopt` 路由）
- Test: `backend/test_worker_runtime.py` 或新增 `backend/test_adopt_gate.py`

**Interfaces:**
- Consumes: `run_team` 的 `TeamOutcome`（含 `flags`、`review` 事件）、`channel` 事件协议。
- Produces:
  - worker：非 ctf2 且存在对外提交目标（`spec.get("ctf2_token")` 或 platform 目标）时，A14 `pass` 后 emit `{"type":"status","status":"needs_human","flags":candidates,"review":...}` 并结束本轮（**不阻塞**）；纯离线手动无目标则照旧 `solved/needs_human`。
  - ctf2 autosolve：A14 `pass` → 照旧 `submit_challenge`；`return`（≤2 轮修订后）或 `pending`/失败 → **fail-open**，仅提交 `trusted_flags`。
  - controller：新增 `adopt_session(session_id: int, adopted: bool)`——批准则把待采用候选标记 solved 并（若有平台）提交，驳回则丢弃候选保留报告。

- [ ] **Step 1: 写失败测试**

`backend/test_adopt_gate.py`：用内存队列 + 假 `run_team` 驱动 `worker_main`，断言（a）非 ctf2 有目标时产出 `status=="needs_human"` 且未调 `submit`；（b）ctf2 autosolve 且 A14 返回 `return`/`pending` 时仍提交 `trusted_flags`（fail-open，不 fail-closed）；（c）`adopt_session(..., True)` 后 `session.state["status"]=="solved"` 且候选里不含仅出现在用户文本里的 flag（只收 `trusted_flags`）。

- [ ] **Step 2: 运行确认失败**

Run: `.venv/bin/python -W error::ResourceWarning -m unittest backend.test_adopt_gate -v`
Expected: FAIL。

- [ ] **Step 3: 实现**

按 Interfaces 落地；`controller.adopt_session` 走 `session.reply`/`reset` 之外的显式状态写（存 `state["pending_adoption"]`），并 `_bump()`。

- [ ] **Step 4: 运行确认通过**

Run: `.venv/bin/python -W error::ResourceWarning -m unittest backend.test_adopt_gate backend.test_worker_runtime -v`
Expected: 全部 PASS。

- [ ] **Step 5: Commit**

```bash
git add backend/worker.py backend/controller.py backend/manager.py backend/test_adopt_gate.py
git commit -m "feat(worker): 提交闸门——非 ctf2 有目标待真人采用，autosolve fail-open 提交 trusted_flags"
```

### Task 7: 异常处理确定性路由

**Files:**
- Modify: `agent/team.py`
- Test: `agent/test_team_offline.py`（新增函数）

**Interfaces:**
- Consumes: `agent/team.py` 的 `findings`、`ask_user`、节点超时、`TARGET_NOT_FOUND` 现有分支。
- Produces: `_handle_exception(event: str, ctx: dict) -> str` ∈ `{"retriage","pause","consult","human","resume"}`，把设计文档 5.6 的 5 行异常表映射为确定性分支；`node_route` 与 worker 的 `TARGET_NOT_FOUND` 重连逻辑接入它。

- [ ] **Step 1: 写失败测试**

`agent/test_team_offline.py` 新增 `test_exception_table()`：对 `{"kind":"wrong_direction"}→"retriage"`、`{"kind":"missing_material"}→"pause"`、`{"kind":"repeat_return"}→"consult"`、`{"kind":"interrupted"}→"resume"`、`{"kind":"suspicious_attachment"}→"human"` 逐一断言 `_handle_exception` 返回值。

- [ ] **Step 2: 运行确认失败**

Run: `.venv/bin/python agent/test_team_offline.py`
Expected: FAIL。

- [ ] **Step 3: 实现**

`team.py` 实现 `_handle_exception`；`report_finding` 触发时改走 `retriage`（A04 重分类→重派）；节点超时/`TARGET_NOT_FOUND` 走 `resume`/`pause` 分支，与现有代码合并而非重复。

- [ ] **Step 4: 运行确认通过**

Run: `.venv/bin/python agent/test_team_offline.py`
Expected: 全部 PASS。

- [ ] **Step 5: Commit**

```bash
git add agent/team.py agent/test_team_offline.py
git commit -m "feat(team): 异常处理确定性路由（retriage/pause/consult/human/resume）"
```

### Task 8: 前端 —— 五中心团队页 + 交接/审核状态

**Files:**
- Modify: `frontend/src/pages/TeamPage.jsx`、`frontend/src/pages/SessionPage.jsx`、`frontend/src/components/FlowGraph.jsx`

**Interfaces:**
- Consumes: 后端团队接口返回的角色 dict 新增 `center`/`a_code`；`session.state.messages` 里新增 `review`/`adopt` 事件。
- Produces: `TeamPage.jsx` 按 `center` 分五组渲染（对应手册图 1）；`SessionPage.jsx` 在单题工作台展示交接单字段 + 审核结论（通过/退回/待确认）+ 采用按钮（`POST /sessions/{id}/adopt`）；`FlowGraph.jsx` 渲染任务流转状态（对应手册图 3）。

- [ ] **Step 1: 写失败检查**

Run: `cd frontend && npm run build`
Expected: 先保证基线可 build（此步为基线确认，非失败测试）。

- [ ] **Step 2: 实现五中心分组**

`TeamPage.jsx`：读 `center` 字段，按五中心分组渲染（无 `center` 的旧角色归「未分组」）。

- [ ] **Step 3: 实现交接/审核状态 + 采用按钮**

`SessionPage.jsx`：渲染 `review` 事件结论与 `needs_human` 待采用态的「采用/驳回」按钮，调 `api.js` 新增 `adoptSession`。

- [ ] **Step 4: 运行确认通过**

Run: `cd frontend && npm run build`
Expected: 无报错。

- [ ] **Step 5: Commit**

```bash
git add frontend/src/pages/TeamPage.jsx frontend/src/pages/SessionPage.jsx frontend/src/components/FlowGraph.jsx frontend/src/api.js
git commit -m "feat(ui): 五中心团队页 + 单题工作台交接/审核状态与采用按钮"
```

### Task 9: 回归 harness —— 团队编排跑固定本地题

**Files:**
- Modify: `agent/test_team_offline.py`
- Test: 自身即回归脚本

**Interfaces:**
- Consumes: `agent/team.py run_team`、`agent/taskbuilder.workflow_for` 的本地题描述。
- Produces: `run_fixed_benchmark() -> dict[str, bool]`，对固定小撮本地题（web/crypto/misc 各若干道）用脚本化假模型驱动 `run_team`，返回每道 `{name: passed}`。

- [ ] **Step 1: 写失败断言**

`agent/test_team_offline.py` 新增 `test_fixed_benchmark_all_pass()`：断言 `run_fixed_benchmark()` 每道 `passed==True`；并打印每道结果供肉眼判断「明显回归」门槛（任一方向由过变挂或多轮均值掉 ≥2 题 → 触发独立并行回退）。

- [ ] **Step 2: 运行确认失败**

Run: `.venv/bin/python agent/test_team_offline.py`
Expected: FAIL（`run_fixed_benchmark` 未定义）。

- [ ] **Step 3: 实现**

实现 `run_fixed_benchmark`，从 `categories/*/registry.py` 取 2–3 道有已知 flag 的题，复用现有 fake `chat_fn`/`complete` 骨架驱动 `run_team`。

- [ ] **Step 4: 运行确认通过**

Run: `.venv/bin/python agent/test_team_offline.py`
Expected: 所选固定子集全 PASS（只挑团队编排用脚本化模型实际能解的题；解不出的留作能力边界记录，不进断言）。

- [ ] **Step 5: Commit**

```bash
git add agent/test_team_offline.py
git commit -m "test(team): 团队编排固定本地题回归 harness"
```
