# 技术卡合并 + legacy 记忆退役 实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 把两套技术卡系统并成一套、退役 legacy 记忆运行时路径、消除 agent 层对 backend 的依赖违规，召回质量提升只留扩展缝。

**Architecture:** 分 A/B/C 三阶段，A（合并技术卡）与 B（退役 legacy）各自独立可回退、单独提交。A 把 12 张手写技巧卡并入 `skill_library/reference/`（唯一检索 `skills.search`），删掉 `agent/knowledge/`；B 删掉 legacy 运行时记忆的 agent/backend/前端三处暴露面，但**保留** `mode()` 对未迁移库返回 `"legacy"` 及 `memories`/`lessons` 表（迁移溯源依赖）；C 只在 `retrieval.py` 留一行 TODO 注释，不改逻辑。

**Tech Stack:** Python 3.14（`backend → agent` 单向依赖）、SQLite、React/Vite 前端、unittest（无 pytest 依赖，项目用 `unittest discover`）。

**Spec:** [docs/design/knowledge-merge-legacy-retire.md](../../design/knowledge-merge-legacy-retire.md)

## Global Constraints

- 依赖方向 `backend → agent` 单向：`agent/` 的非测试文件不得出现 `from backend` / `import backend`。
- `memories`/`lessons` 表**不删**；`backend/memory/switch.py` 的 `mode()` 对未迁移库**继续**返回 `"legacy"`（`scripts/memory_rollback_drill.py`、`memory_copy_audit.py`、`migrate_memory.py` 依赖）。
- 12 张技巧卡内容**不删**，只加 frontmatter；`stage: search`、`kind: reference`、`domain: [<dir>]`、`phase: expert`、`tags: [<dir>, technique]`。
- 工具是「能力」不是「解法」：不新增任何解题库函数。
- 每个阶段单独 commit，A 与 B 可独立回退；commit message 遵循仓库风格（`refactor(...)`/`chore(...)`），末尾附 `Co-Authored-By: Claude Code <noreply@anthropic.com>`。
- 真实模型调用 0 次；全部验证走离线假模型 + 现成回归套件。

## Review Focus

1. **`search_knowledge` 合并后查空**：12 张卡 `stage: search` 只在命中时读全文，若查询不匹配会返回「无覆盖」。已知技巧名（如「SQL 注入过滤绕过」）必须能检索到对应卡 → Task 2 的 `test_technique_searchable` 钉住。
2. **`ctc_decode` 挪 ctc.json 后路径断了**：crypto/misc 靠它查中文电码，路径错就全挂 → Task 1 跑 `agent/categories/crypto/test_offline.py` 钉住。
3. **未迁移库（`mode=="legacy"`）控制台仍要能启动、迁移演练仍要能跑**：`mode()` 必须继续返回 `"legacy"`，`/status` 仍要能对 legacy 库返回 `mode` → Task 9 跑 `backend/memory/test_migration.py` 钉住。
4. **agent 层日后又 import backend**（违规回潮）→ Task 5 的 `test_agent_has_no_backend_import` 钉住。
5. **团队无记忆（`memory=None`）时 harvest 节点不再有写教训工具**：离线团队测试的「收割」断言需同步改，且不能引入 flag 泄露 → Task 7 跑 `agent/test_team_offline.py` 钉住。

---

## 阶段 A — 技术卡合并

### Task 1: 导入 12 张技巧卡 + 迁移 ctc.json

**Files:**
- Create: `agent/skill_library/reference/technique-<stem>.md`（12 个）
- Modify: `agent/tools/ctc.py`（改 `_DATA` 路径）
- Move: `agent/knowledge/data/ctc.json` → `agent/data/ctc.json`
- Test: `agent/test_technique_cards.py`（新建）

**12 个 stem**（源 `agent/knowledge/techniques/<dir>/<stem>.md`）：
`geffe-lfsr-correlation`、`rsa-non-coprime-e`（crypto）；`re-methodology`（reverse）；`command-injection-filter-bypass`、`gopher-ssrf`、`ldap-injection`、`nodejs-buffer-leak`、`php-string-escape`、`request-header-forgery`、`sqli-filter-bypass`、`ssti`、`xxe`（web）。

**Interfaces:**
- Produces: `agent.skills.entries()` 新增 12 条 `id="technique-<stem>"` 的 entry，`stage=="search"`、`kind=="reference"`、`domain==[<dir>]`、`phase=="expert"`、`tags==[<dir>,"technique"]`。

- [ ] **Step 1: 写测试** `agent/test_technique_cards.py`

```python
import agent.skills as S

def test_technique_cards_imported():
    tech = [e for e in S.entries() if str(e["id"]).startswith("technique-")]
    assert len(tech) == 12
    assert all(e["stage"] == "search" and e["kind"] == "reference" and e["phase"] == "expert" for e in tech)
    assert all(e["domain"] for e in tech)
    web = [e for e in tech if e["domain"] == ["web"]]
    assert len(web) == 9
```

- [ ] **Step 2: 跑测试确认失败**

Run: `python agent/test_technique_cards.py`
Expected: FAIL（`entries()` 尚无 `technique-*`，`assert len(tech) == 12` 失败）

- [ ] **Step 3: 迁移 12 张卡**

对每个源文件 `agent/knowledge/techniques/<dir>/<stem>.md`，在正文顶部加 frontmatter 后写入 `agent/skill_library/reference/technique-<stem>.md`：

```markdown
---
id: technique-<stem>
name: <源文件 `# ` 标题行文字（去掉 `# `）>
description: <源文件 `**一句话**` 行去掉前缀 `**一句话**` 与首尾 `：: ` 后的同段文字（续到 `## ` 或空行为止，与已删除的 `load_techniques` 原解析一致）>
tags: [<dir>, technique]
stage: search
domain: [<dir>]
phase: expert
---

<源文件原正文，原样保留>
```

`<dir>` ∈ {crypto, reverse, web}。`name`/`description` 从源文件读出（`# ` 行、`**一句话**` 行），不改正文。

- [ ] **Step 4: 迁移 ctc.json 并改路径**

`mkdir -p agent/data && mv agent/knowledge/data/ctc.json agent/data/ctc.json`；改 `agent/tools/ctc.py:15` 为 `_DATA = Path(__file__).resolve().parent.parent / "data" / "ctc.json"`。

- [ ] **Step 5: 跑测试确认通过 + ctc 回归**

Run: `python agent/test_technique_cards.py && python agent/categories/crypto/test_offline.py`
Expected: 全 PASS（技巧卡已导入；ctc_decode 仍能读中文电码表）

- [ ] **Step 6: Commit**

```bash
git add agent/skill_library/reference/technique-*.md agent/data/ctc.json agent/tools/ctc.py agent/test_technique_cards.py
git rm agent/knowledge/data/ctc.json
git commit -m "refactor(knowledge): 导入 12 张技巧卡到技能库，ctc.json 迁到 agent/data"
```

### Task 2: `knowledge_tool` 只留 `search_skills`

**Files:**
- Modify: `agent/tools/knowledge.py`
- Test: `agent/test_technique_cards.py`（加 `test_technique_searchable`）

**Interfaces:**
- Consumes: Task 1 的 12 条 `technique-*` entry（经 `resolve(["tag:web"])` + `search` 检索到）。
- Produces: `knowledge_tool(category)` 的 handler 只调 `search_skills`，不再 import/调用 `search_techniques`、`search_memories`。

- [ ] **Step 1: 写测试**（追加到 `agent/test_technique_cards.py`）

```python
def test_technique_searchable():
    cards = S.resolve(["tag:web"], category="web")
    assert S.search(cards, "SQL 注入过滤绕过")
```

- [ ] **Step 2: 改 `knowledge_tool`**

删 `agent/tools/knowledge.py` 的 `from agent.knowledge import search_memories, search_techniques`（L11）；删 handler 里的 `search_techniques(...)`（L34-36）与 `search_memories(...)`（L42-45）两段，只保留 `search_skills` 段（L37-41）。保留 `redact_flags`（`agent/skills.py` 仍引用）。

- [ ] **Step 3: 跑测试**

Run: `python agent/test_technique_cards.py && python agent/categories/web/test_offline.py`
Expected: 全 PASS；`test_technique_searchable` 断言 `search` 返回非空（命中 `technique-sqli-filter-bypass`）

- [ ] **Step 4: Commit**

```bash
git add agent/tools/knowledge.py agent/test_technique_cards.py
git commit -m "refactor(knowledge): search_knowledge 只走 skills.search，停用朴素检索与旧记忆池"
```

### Task 3: 移除 3 个 workflow.py 的 `with_techniques`

**Files:**
- Modify: `agent/categories/web/workflow.py`、`agent/categories/misc/workflow.py`、`agent/categories/forensics/workflow.py`

**Interfaces:**
- Produces: 三个 workflow 模块不再 import `agent.knowledge`；返回的 `system` 不再追加技巧索引（团队路径已由 `team.py` 的 `skills.index()` 提供参考卡索引）。

- [ ] **Step 1: 删 import 与调用**

每个文件删 `from agent.knowledge import with_techniques`，并把 `with_techniques(<system>, ...)` 换成 `<system>`（直接返回原 system）。涉及：web L64/L71、misc L61/L66、forensics L64。

- [ ] **Step 2: 跑离线团队回归**

Run: `python agent/test_team_offline.py`
Expected: PASS（团队组装不再依赖 `agent.knowledge`）

- [ ] **Step 3: Commit**

```bash
git add agent/categories/web/workflow.py agent/categories/misc/workflow.py agent/categories/forensics/workflow.py
git commit -m "refactor(knowledge): 团队工作流停用 with_techniques 技巧索引"
```

### Task 4: 删除 `agent/knowledge/` 模块

**Files:**
- Delete: `agent/knowledge/__init__.py`（`ctc.json` 已在 Task 1 迁走）

**Interfaces:**
- Produces: `agent/` 内不再有任何 `agent.knowledge` import；消除 `agent/knowledge/__init__.py` 的一处 `from backend...` 违规。

- [ ] **Step 1: 确认无残留引用**

Run: `grep -rn "agent.knowledge\|from agent\.knowledge\|import agent\.knowledge" agent/ backend/ --include="*.py" | grep -v pyc`
Expected: 空（Task 2/3 已清掉 `tools/knowledge.py` 与 3 个 workflow 的引用）

- [ ] **Step 2: 删目录**

`git rm -r agent/knowledge/__init__.py`（`techniques/`、`data/` 已空或迁走；确认 `__pycache__` 一并清掉）。

- [ ] **Step 3: 回归**

Run: `python agent/test_skill_search.py && python agent/test_technique_cards.py`
Expected: 全 PASS

- [ ] **Step 4: Commit**

```bash
git rm -r agent/knowledge
git commit -m "refactor(knowledge): 删除 agent/knowledge 模块，统一到技能库"
```

---

## 阶段 B — legacy 退役

### Task 5: 加「agent 层零 backend import」红锚测试

**Files:**
- Create: `agent/test_no_backend_import.py`

**Interfaces:**
- Produces: 不变量 `agent/` 非测试文件无 `from backend`/`import backend`（当前剩 `agent/memory.py` 一处，Task 6 修掉后转绿）。

- [ ] **Step 1: 写测试**

```python
from pathlib import Path
AGENT = Path(__file__).resolve().parent

def _sources():
    for p in AGENT.rglob("*.py"):
        if "test" in p.stem or p.name.startswith("test_"):
            continue
        yield p

def _violations():
    return [f"{p.relative_to(AGENT)}: {s.strip()}" for p in _sources()
            for s in p.read_text(errors="replace").splitlines()
            if s.strip().startswith(("from backend", "import backend"))]

def test_agent_has_no_backend_import():
    assert _violations() == []
```

- [ ] **Step 2: 跑测试确认失败**

Run: `python agent/test_no_backend_import.py`
Expected: FAIL，`_violations()` 含 `memory.py: from backend.db import DEFAULT_PATH`、`memory.py: from backend.memory.switch import legacy_enabled`

- [ ] **Step 3: Commit**（红锚先入库，回退点清晰）

```bash
git add agent/test_no_backend_import.py
git commit -m "test(agent): 钉住 agent 层不得 import backend 的不变量"
```

### Task 6: 退役 `agent/memory.py` legacy 层

**Files:**
- Modify: `agent/memory.py`（缩到只剩 P1 的 `recall_lesson_tool`）

**Interfaces:**
- Consumes: 无（`recall_lesson_tool(memory)` 是 duck-typed，`memory` 由 worker 注入）。
- Produces: `agent.memory.recall_lesson_tool(memory) -> Tool`（唯一导出）；删除 `recall_tool`/`harvest_lesson_tool`/`embed`/`add_lesson`/`search_lessons`/`list_lessons`/`delete_lesson` 及 sentence-transformers/numpy/sqlite3 import。

- [ ] **Step 1: 重写 `agent/memory.py`**

保留模块 docstring（改写为「P1 显式召回工具」）+ `from agent.loop import Tool` + `recall_lesson_tool(memory)`（原 L321-346 原样）。删除其余全部（`_SCHEMA`/`EMBED_MODEL`/`MERGE_THRESHOLD`/`_get_model`/`embed`/`_conn`/`_decode`/`_rows`/`_ADDR_RE`/`_challenge_specific`/`add_lesson`/`search_lessons`/`list_lessons`/`delete_lesson`/`recall_tool`/`harvest_lesson_tool` 以及 `from backend.db import DEFAULT_PATH`、`from backend.memory.switch import legacy_enabled`、`from agent.tools.knowledge import redact_flags`、`import numpy`、`import sqlite3`、`from sentence_transformers import ...`）。

- [ ] **Step 2: 跑红锚测试确认转绿**

Run: `python agent/test_no_backend_import.py`
Expected: PASS（agent 层已无 backend import）

- [ ] **Step 3: 跑记忆 seam 测试**

Run: `python agent/test_loop_memory_seam.py`
Expected: PASS（P1 `recall_lesson_tool` 仍工作）

- [ ] **Step 4: Commit**

```bash
git add agent/memory.py agent/test_no_backend_import.py
git commit -m "refactor(memory): 退役 agent/memory.py legacy 教训层，仅留 P1 recall_lesson"
```

### Task 7: `team.py` 去 legacy recall/harvest

**Files:**
- Modify: `agent/team.py`
- Test: `agent/test_team_offline.py`（更新断言）

**Interfaces:**
- Consumes: Task 6 的 `agent.memory.recall_lesson_tool`（唯一导出）。
- Produces: `_run_node` 只挂 P1 `recall_lesson_tool(memory)`（`memory is not None` 时）；无记忆时不挂任何 recall/harvest 工具。

- [ ] **Step 1: 改 import 与分支**

`agent/team.py:35` 改 `from agent.memory import recall_lesson_tool`；删 L453 `recall = recall_tool(scope=category)`、L457 `legacy_recall = ...`，L456 `p1_recall` 不变，L476/L479 的 `p1_recall + legacy_recall` 改 `p1_recall`；删 L533 `node_tools.append(harvest_lesson_tool(scope=category))` 及其 `else` 分支的「知识收割规则」文案（L534-540），harvest 无记忆时走 L474 `elif member.get("kind") in ("explorer","harvest")` 分支（只 skill_tool + ask_tool）。

- [ ] **Step 2: 更新离线团队测试**

`agent/test_team_offline.py` 现驱动 `memory=None`。核对并更新：无记忆时不再断言 `harvest_lesson`/`recall_lesson` 工具存在；「收割」断言（若存在）改为「harvest 节点仍被执行、但不写教训」。保持原有的 flag 泄露断言（`o.flag is None`、`o.flags == []`）不变。

- [ ] **Step 3: 跑测试**

Run: `python agent/test_team_offline.py`
Expected: PASS

- [ ] **Step 4: Commit**

```bash
git add agent/team.py agent/test_team_offline.py
git commit -m "refactor(memory): team.py 去掉 legacy recall/harvest，仅 P1 recall_lesson"
```

### Task 8: 退役 Manager/controller 的 legacy 记忆方法

**Files:**
- Modify: `backend/manager.py`、`backend/controller.py`

**Interfaces:**
- Produces: `Manager` 不再有 `_memory_row`/`add_memory`/`list_memories`/`search_memories`；`memory_mode` 只剩 `p1`/`recovery`/`off`/`legacy`（`legacy` 仅作「P1 未激活」状态，无任何实时 I/O）。

- [ ] **Step 1: 删 Manager legacy 方法**

`backend/manager.py`：删 `_memory_row`（L61）、`add_memory`（L1044-1054）、`_remember` 里 `if self.memory_mode == "legacy" and (writeup or title):` 分支（L1063-1068，保留 L1070-1071 的 `remove_failed`）、`memory_count` 的 `memories` 分支（L1076 改为 `return active_count(...) if self.memory_mode == "p1" else 0`）、`list_memories`（L1078-1085）、`search_memories`（L1087-1098）；L474 `not in ("legacy","p1")` 改 `!= "p1"`。

- [ ] **Step 2: 改 controller 分支**

`backend/controller.py:106` `manager.memory_mode in ("legacy","p1")` 改 `== "p1"`。

- [ ] **Step 3: 跑后端回归**

Run: `ODELE_DB=:memory: .venv/bin/python -m unittest backend.test_reviews backend.test_session_keys backend.test_worker_runtime -q`
Expected: 全 PASS

- [ ] **Step 4: Commit**

```bash
git add backend/manager.py backend/controller.py
git commit -m "refactor(memory): 退役 Manager 的 legacy memories 读写方法"
```

### Task 9: 退役 switch.legacy_enabled + api.py /lessons + console.compatible + distill 脚本

**Files:**
- Modify: `backend/memory/switch.py`、`backend/memory/api.py`、`backend/memory/console.py`
- Delete: `scripts/distill_harvested.py`
- Test: `backend/memory/test_api.py`（删 `/lessons` 用例）

**Interfaces:**
- Produces: `switch.mode()` 保留并**继续**对未迁移库返回 `"legacy"`；`legacy_enabled()` 删除；`/api/memory/lessons` GET/DELETE 删除；`console.compatible` 删除。

- [ ] **Step 1: 删 `legacy_enabled`**

`backend/memory/switch.py` 删 `legacy_enabled`（L70-74）及其 `from contextlib import closing`（若无其他使用）与 `sqlite3` 相关未用 import。**不动** `mode()`。

- [ ] **Step 2: 删 api.py /lessons**

`backend/memory/api.py` 删 `legacy()` 辅助（L107-113）、`@router.get("/lessons")`（L215-225）、`@router.delete("/lessons/{lesson_id}")`（L227-239）。`console.py` 删 `compatible()`（L110-…，仅被 /lessons 调用）。

- [ ] **Step 3: 删一次性脚本**

`git rm scripts/distill_harvested.py`（用 `legacy_enabled` 蒸馏 harvested 卡，已无用途）。

- [ ] **Step 4: 更新 test_api.py 并跑全套记忆测试**

删 `backend/memory/test_api.py` 中断言 `/lessons` 的用例。

Run: `ODELE_DB=:memory: .venv/bin/python -m unittest discover -s backend/memory -t . -q`
Expected: 全 PASS（含 `test_migration.py`——`mode()=="legacy"` 探测仍工作）

- [ ] **Step 5: Commit**

```bash
git add backend/memory/switch.py backend/memory/api.py backend/memory/console.py backend/memory/test_api.py
git rm scripts/distill_harvested.py
git commit -m "refactor(memory): 退役 legacy_enabled 与 /lessons 端点，保留 mode() 迁移探测"
```

### Task 10: 退役前端 legacy 记忆 UI

**Files:**
- Modify: `frontend/src/api.js`、`frontend/src/pages/MemoryPage.jsx`
- Delete: `frontend/src/pages/LegacyMemoryPage.jsx`

**Interfaces:**
- Produces: 前端不再有 `getMemoryLessons`/`deleteMemoryLesson`/legacy 回退；`MemoryPage` 对 `mode=='legacy'` 显示「P1 未启用」占位。

- [ ] **Step 1: 删 api.js legacy 函数**

`frontend/src/api.js` 删 `getMemoryLessons`（L57-63）、`deleteMemoryLesson`（L84）、`memoryStatus` 里 catch 分支的 legacy 回退（L73-75）；`memoryStatus` 对 `mode=='legacy'` 直接返回 `info`（不再调旧接口）。

- [ ] **Step 2: 删 LegacyMemoryPage + 改 MemoryPage**

`git rm frontend/src/pages/LegacyMemoryPage.jsx`。`frontend/src/pages/MemoryPage.jsx` 删 `import LegacyMemoryPage`（L8）与 `status.mode === 'legacy'` 分支（L281），改为 `mode=='legacy' || mode=='off'` 时渲染「当前数据库未启用 P1 记忆」占位。

- [ ] **Step 3: 前端构建**

Run: `cd frontend && npm run build -- --outDir "$(mktemp -d)/ui"`
Expected: 构建通过，无 `LegacyMemoryPage` 悬空 import

- [ ] **Step 4: Commit**

```bash
git add frontend/src/api.js frontend/src/pages/MemoryPage.jsx
git rm frontend/src/pages/LegacyMemoryPage.jsx
git commit -m "refactor(ui): 退役旧版记忆页面与 /lessons 前端调用"
```

---

## 阶段 C — 召回占位 + 全量回归

### Task 11: 召回占位 TODO + 全量回归收口

**Files:**
- Modify: `backend/memory/retrieval.py`（顶部加 TODO 注释，不改逻辑）

**Interfaces:**
- Produces: 记录嵌入召回扩展缝（`Access.strategy` 新增 `p1-embed-v1` 的入口 + 数据/模型要求），供后续增量使用。

- [ ] **Step 1: 加 TODO 注释**

`backend/memory/retrieval.py` 顶部 docstring 后加一段注释（不 import、不改函数）：

```python
# 扩展缝（见 docs/design/knowledge-merge-legacy-retire.md 第六节）：
# 未来嵌入召回 = 新增 Access.strategy "p1-embed-v1"，在 _load/_relevance 用向量相似度替代
# _hit/_relevance 词面打分。数据要求：memory_revisions 增嵌入列或新 memory_embeddings 表
# （legacy lessons.embedding 已随退役消失）；模型 bge-small-zh-v1.5 归 backend/memory。
# 授权不变：仍只在 Access 已授权 lesson 集合内排序。
```

- [ ] **Step 2: 全量回归**

Run:

```sh
ODELE_DB=:memory: ODELE_MEMORY_MODE=auto HF_HUB_OFFLINE=1 DEEPSEEK_API_KEY='' CTF_API_KEY='' \
  .venv/bin/python -m unittest discover -s backend/memory -t . -q
ODELE_DB=:memory: .venv/bin/python -m unittest backend.test_reviews backend.test_worker_runtime backend.test_session_keys -q
python agent/test_no_backend_import.py
python agent/test_technique_cards.py
python agent/test_skill_search.py
python agent/test_team_offline.py
python agent/categories/web/test_offline.py
python agent/categories/crypto/test_offline.py
grep -rn "from backend\|import backend" agent/ --include="*.py" | grep -v test
(cd frontend && npm run build -- --outDir "$(mktemp -d)/ui")
```

Expected: 记忆 299 测试全绿；后端回归绿；离线测试绿；`grep` 空；前端构建通过。

- [ ] **Step 3: Commit**

```bash
git add backend/memory/retrieval.py
git commit -m "docs(memory): 记录嵌入召回扩展缝（占位，不改逻辑）"
```

---

## 收口检查（自审清单）

- [ ] 设计文档第六节（召回占位）已覆盖 → Task 11。
- [ ] 设计文档 A 阶段 4 个子项 → Task 1–4。
- [ ] 设计文档 B 阶段 5.1/5.1b 表逐行 → Task 6–10（含前端/API 面）。
- [ ] `mode()` 对未迁移库仍返回 `"legacy"` → Task 9 Step 4 的 `test_migration.py`。
- [ ] 12 张卡内容未删、`stage: search` → Task 1 Step 3 + `test_technique_cards_imported`。
