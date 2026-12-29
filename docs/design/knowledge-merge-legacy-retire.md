# 技术卡合并 + legacy 记忆退役 + 召回占位

**状态：设计待审（2026-12-29）。** 两条重构一起做：① 把两套技术卡系统并成一套；② 退役 legacy 记忆运行时路径、清理 agent→backend 依赖违规。召回质量提升（中文分词 / 嵌入召回）本次**不开发**，只预留扩展缝。

前置阅读：[R3→R6 计划](memory-r3-r6.md) · [ROADMAP「待重构」](../../ROADMAP.md) · [CLAUDE.md](../../CLAUDE.md)（依赖方向 `backend → agent` 单向、工具是「能力」不是「解法」）。

## 一、目标与动机

`agent` 层现在有**两套技术卡**（`knowledge/techniques/` + `skill_library/`）、**两套检索**（`search_techniques` 朴素子串 vs `skills.search` idf 加权）、**三层记忆**（`memories` 表 / `lessons` 表 / P1），且 agent 层有两处 `from backend...` 的依赖方向违规。这些是同一团纠缠：`search_knowledge` 工具把 `search_techniques + search_skills + search_memories` 三样缝在一起，而 `search_memories`、legacy `recall_tool`/`harvest_lesson_tool` 又是那两处违规的唯一来源。

**目标**：

1. 单一技能库（`skill_library/`）＋ 唯一检索（`skills.search`），12 张手写技巧卡并入，`knowledge/` 模块删除。
2. 单一记忆路径（P1 `recall_lesson`），legacy 运行时记忆（`memories`/`lessons` 表的实时读写、`search_memories`、legacy `recall_tool`/`harvest_lesson_tool`）退役。
3. agent 层零 `backend` import。
4. 召回质量提升留下可扩展的缝（占位设计），不动 `retrieval.py` 的现行语义。

**非目标**：不改 P1 的授权/条件/预算语义；不删 `memories`/`lessons` 表（迁移溯源依赖，见下）；不实现嵌入召回。

**反目标**：不重引入 agent→backend import；不丢失 12 张技巧卡的 CTF 调优内容（并入库而非删库）；不回归 78 道就绪题或 299 个记忆测试。

## 二、决策记录（已拍板）

| 决策 | 结论 |
|---|---|
| legacy 记忆命运 | **退役**（删运行时路径，保留迁移溯源） |
| 召回质量提升 | **暂缓开发，先占位设计**（本次只记录扩展缝与数据要求） |
| 12 张技巧卡 | **并入** `skill_library/reference/`，`stage: search` + `technique` tag，不删内容 |

## 三、现状：耦合点（代码实情）

### 3.1 两套技术卡 + 两套检索

| 系统 | 卡片 | frontmatter | 检索 |
|---|---|---|---|
| `agent/knowledge/techniques/` | 12 张（web 9、crypto 2、reverse 1） | 无 | `search_techniques`（全 token 子串） |
| `agent/skill_library/` | 数百张（methods/reference） | 有 | `skills.search`（idf 加权 + 区分度门槛） |

`search_knowledge` 工具（[agent/tools/knowledge.py](agent/tools/knowledge.py) `knowledge_tool`）已把三样缝在一起：`search_techniques(category,query)` + `search_skills(skill_items,query)` + `search_memories(query,...)`。合并 = 删前者的朴素检索和 12 张重复卡，只留 `skills.search`。

### 3.2 agent→backend 依赖违规（两处）

- [agent/memory.py:24-25](../../agent/memory.py#L24-L25)：`from backend.db import DEFAULT_PATH` + `from backend.memory.switch import legacy_enabled`
- [agent/knowledge/__init__.py:76-77](../../agent/knowledge/__init__.py#L76-L77)：同上

两处都只为 legacy 记忆服务，退役后自然消除。

### 3.3 三层记忆

| 层 | 表 | 访问点 | 状态 |
|---|---|---|---|
| episodic 题解原文 | `memories` | `search_memories`（knowledge）、`Manager.list_memories`/`search_memories` | legacy，退役 |
| 语义教训（向量） | `lessons` | `agent/memory.py` 的 `recall_tool`/`harvest_lesson_tool`（sentence-transformers） | legacy，退役 |
| P1 | `memory_*` | 依赖注入的 `recall_lesson_tool(memory)` | 保留（唯一路径） |

### 3.4 关键区分：两种「legacy」

1. **运行时 legacy**（本次退役）：agent 侧实时读写 `memories`/`lessons` 表、`legacy_enabled` gate、`memory_mode=="legacy"` 分支。
2. **迁移溯源 legacy**（**保留**）：`backend/memory/audit.py` 的 `LEGACY` 字典、`legacy_map`/`migration_manifest` 表、`console.py`/`longterm.py` 里 `source_table='lessons'/'memories'` 的 provenance 查询、`scripts/migrate_memory.py` + `memory_copy_audit.py` + `memory_rollback_drill.py` 里 `mode(db)=="legacy"` 的**迁移/回退演练**。

结论：`mode()` **继续**对未迁移库返回 `"legacy"`（迁移演练依赖它探测迁移前状态）；只删 `legacy_enabled()` 和 agent 侧的实时读写。`memories`/`lessons` 表**不删**——迁移审计 `verify_legacy_row` 会拿它们核对 `legacy_map` 的 digest。

## 四、阶段 A — 技术卡合并

### 4.1 12 张卡并入

把 `agent/knowledge/techniques/{web,crypto,reverse}/*.md` 转成带 frontmatter 的 reference 卡，落到 `agent/skill_library/reference/`（文件名 `technique-<slug>.md`），frontmatter 示例：

```yaml
---
id: technique-sqli-filter-bypass
name: SQL 注入过滤绕过
description: WAF 过滤空格/or/and/information_schema 后，用 /**/、&&/||、替代表、无列名注入。
tags: [web, technique]
stage: search        # 按需检索，不进索引（避免再挤占已截断的索引）
domain: [web]
phase: expert
---
```

- 12 张卡的原始正文保留，只在顶部加 frontmatter（正文用 `# 标题` + `**一句话**` + `## 套路` + `## 坑` 结构，无需改写）。
- `stage: search`：这些卡是「按需展开」的深度内容，不进系统提示索引；`search_knowledge` / `search_role_skill` 命中时读全文。现有 Hello-CTF 卡（`web-sql-injection` 等）已覆盖同主题的 `stage: index` 一行索引，不会丢「索引可见性」。

### 4.2 文件改动

| 文件 | 改动 |
|---|---|
| `agent/skill_library/reference/technique-*.md` | 新增 12 张卡（内容迁移 + frontmatter） |
| [agent/knowledge/__init__.py](../../agent/knowledge/__init__.py) | 删除整个模块（`search_techniques`/`load_techniques`/`with_techniques`/`search_memories`/`_cards`/`_query_tokens` 全部移除） |
| [agent/tools/knowledge.py](../../agent/tools/knowledge.py) | `knowledge_tool` 删 `search_techniques` 与 `search_memories`，只留 `search_skills`；`redact_flags` 保留（`skills.py` 仍引用） |
| [agent/tools/ctc.py:15](../../agent/tools/ctc.py#L15) | `_DATA` 路径 `knowledge/data/ctc.json` → `agent/data/ctc.json`（文件随迁） |
| `agent/data/ctc.json` | 新增（从 `knowledge/data/` 挪来） |
| [agent/categories/web/workflow.py](../../agent/categories/web/workflow.py) | 删 `from agent.knowledge import with_techniques` 及 `with_techniques(...)` 调用（L64/L71） |
| [agent/categories/misc/workflow.py](../../agent/categories/misc/workflow.py) | 同上（L61/L66） |
| [agent/categories/forensics/workflow.py](../../agent/categories/forensics/workflow.py) | 同上（L64） |
| `agent/knowledge/` | 目录删除（ctc.json 迁走后） |

**说明**：`with_techniques` 的作用是往 system prompt 塞 12 张卡的一句话索引。团队路径（`team.py`）已通过 `skills.index()` 注入 `stage: index` 参考卡的一行索引，覆盖同主题；单 Agent 路径用 `knowledge_tool` 按需检索。删 `with_techniques` 不丢索引可见性。

## 五、阶段 B — legacy 退役 + 记忆结构清理

### 5.1 文件改动

| 文件 | 改动 |
|---|---|
| [agent/memory.py](../../agent/memory.py) | 删 `_get_model`/`embed`/`_conn`/`_decode`/`_rows`/`_challenge_specific`/`add_lesson`/`search_lessons`/`list_lessons`/`delete_lesson`/`recall_tool`/`harvest_lesson_tool`、`_SCHEMA`/`EMBED_MODEL`/`MERGE_THRESHOLD`、sentence-transformers/numpy/sqlite3 import、`from backend.db import DEFAULT_PATH`、`from backend.memory.switch import legacy_enabled`、`from agent.tools.knowledge import redact_flags`。**保留** `recall_lesson_tool(memory)`（P1 duck-typed）。模块退化为只含 P1 显式召回的单函数 |
| [agent/team.py:35](../../agent/team.py#L35) | `from agent.memory import harvest_lesson_tool, recall_lesson_tool, recall_tool` → `from agent.memory import recall_lesson_tool` |
| [agent/team.py:453-457](../../agent/team.py#L453-L457) | 删 `recall = recall_tool(scope=category)` 与 `legacy_recall`；`p1_recall + legacy_recall` → `p1_recall`（L476/L479） |
| [agent/team.py:533-540](../../agent/team.py#L533-L540) | 删 `harvest_lesson_tool(scope=category)` 及 harvest 无记忆分支的「知识收割规则」文案；无记忆时 harvest 走 `elif member.get("kind") in ("explorer","harvest")` 分支（只有 skill_tool + ask_tool） |
| [backend/manager.py](../../backend/manager.py) | 删 `_memory_row`（L61）、`add_memory`（L1044，唯一调用方是 `_remember` 的 legacy 分支）、`_remember` 里的 `memory_mode=="legacy"` 写库分支（L1063-1068，保留 `remove_failed`）、`memory_count` 的 `memories` 计数（L1076 简化为只留 P1 `active_count`）、`list_memories`（L1078）、`search_memories`（L1087，**三者均无调用方，是死代码**）。（**修订**：`require_tasks` L474 保持 `not in ("legacy","p1")` **不改**——`legacy` 是「模式」（未迁移库仍要建 session），退役的只是 memories 表 I/O） |
| [backend/controller.py:106](../../backend/controller.py#L106) | **不动**（**修订**：`_cleanup_stale_envs` 保持 `in ("legacy","p1")`——`legacy` 是正常模式，非记忆 I/O） |
| [backend/memory/switch.py](../../backend/memory/switch.py) | 删 `legacy_enabled()`；**保留** `mode()`（对未迁移库仍返回 `"legacy"`，迁移演练依赖） |
| [backend/memory/api.py](../../backend/memory/api.py) | 删 `legacy()` 辅助及 `/lessons` GET/DELETE 里的 `if current=="legacy"` 直读分支（直读 legacy `lessons` 表）。（**修订：保留** p1/recovery 模式的 `/lessons`，经 `compatible` 读 `legacy_map` 溯源 + P1 表，非 legacy 表 I/O） |
| [backend/memory/console.py](../../backend/memory/console.py) | **不动**（**修订：保留** `compatible()`，它是 P1 读 `legacy_map` 溯源，非 legacy 表 I/O） |
| `scripts/distill_harvested.py` | 删除（一次性脚本，用 `legacy_enabled` 把 harvested 卡蒸馏进 `lessons`，已无用途） |
| [backend/db.py](../../backend/db.py) | **不动**：`memories`/`lessons` 表保留（迁移审计 `verify_legacy_row` 依赖），只是不再有运行时读写 |

### 5.1b 前端 legacy 面

| 文件 | 改动 |
|---|---|
| [frontend/src/api.js](../../frontend/src/api.js) | 删 `getMemoryLessons`（L58）、`deleteMemoryLesson`（L84）、`memoryStatus` 里的 legacy 回退（L73-75）；`memoryStatus` 对 `mode=='legacy'` 不再走旧接口 |
| [frontend/src/pages/LegacyMemoryPage.jsx](../../frontend/src/pages/LegacyMemoryPage.jsx) | 删除整个文件 |
| [frontend/src/pages/MemoryPage.jsx:281](../../frontend/src/pages/MemoryPage.jsx#L281) | 删 `status.mode === 'legacy'` 分支；`mode=='legacy'`（未迁移库）时展示「P1 未启用 / 旧库未迁移」占位，不再渲染旧教训列表 |

### 5.2 收尾后 agent 层依赖检查

```sh
grep -rn "from backend\|import backend" agent/ --include="*.py" | grep -v test
# 期望：空（测试文件 import backend.worker 属正常，不在 agent 运行时路径）
```

### 5.3 需要同步的测试

退役会碰 legacy 分支的离线测试，需逐个核对并更新：

| 测试 | 处理 |
|---|---|
| `agent/test_team_offline.py` | 确认其驱动 `memory=None`（legacy 分支）；退役后无记忆分支不再挂 `recall_lesson`/`harvest_lesson`，断言需更新 |
| `agent/test_loop_memory_seam.py` | 核对是否断言 `recall_tool`/legacy；更新为 P1 语义 |
| `backend/memory/test_*.py`（299 个） | 迁移类（`test_migration.py` 等）保留 `mode()=="legacy"` 断言，不删；无测试断言 `legacy_enabled` 存活 |
| `agent/test_skill_search.py`、`agent/categories/*/test_offline.py` | 核对是否 import `agent.knowledge`；更新 import 到 `agent.skills` |
| `backend/memory/test_api.py` | 核对是否断言 `/lessons` 端点；删对应用例 |
| `frontend` 构建 | `cd frontend && npm run build` 通过（删 `LegacyMemoryPage` 后无悬空 import） |

## 六、阶段 C — 召回占位设计（本次只设计不开发）

现行召回扩展点已在 [backend/memory/retrieval.py](../../backend/memory/retrieval.py) 的 `Access.strategy`（`p1-text-v1`…`p1-text-v4`，全是词面命中）。嵌入召回是新增一个 strategy，不触碰授权/条件/预算。

**占位内容**（写进本文档 + 在 `retrieval.py` 顶部留一行 TODO 注释，不改逻辑）：

1. **扩展点**：`Access.strategy` 命名空间开放；未来加 `"p1-embed-v1"`，替换 `_load`/`_relevance` 的词面打分（`_hit`/`_relevance`）为向量相似度。
2. **数据要求**：legacy `lessons.embedding` 是当前唯一嵌入存储，退役后消失。未来需给 `memory_revisions` 增嵌入列或新建 `memory_embeddings` 表（迁移）；嵌入维度跟随模型。
3. **模型要求**：`bge-small-zh-v1.5`（现于退役的 `agent/memory.py`）未来归到 `backend/memory`（或 worker 侧 embedder），不回落 agent 层。
4. **查询来源**：显式 `recall_lesson(query_text)` 已提供模型自述的技巧名，天然是嵌入查询的输入，无需再派生关键词（这正是 R3-2 的结论）。
5. **约束**：嵌入召回同样必须走 `Access` 的已授权 lesson 集合（`query.keywords` 语义对应「向量查询」，只改排序不改授权范围）。

## 七、顺序与回退

1. **A 先做**（自包含，独立可回退）：合并技术卡，删 `knowledge/`，`search_knowledge` 只剩 `search_skills`。
2. **B 其次**（依赖 A 已删 `search_memories`）：退役 legacy 运行时路径，修 agent→backend 违规。
3. **C 只留占位**：不改代码逻辑。

A、B 各自独立可回退（A 回退 = 恢复 `knowledge/`；B 回退 = 恢复 legacy 分支）。每个阶段单独提交。

## 八、验收

- **A**：`grep "agent.knowledge"` 全空；`search_knowledge` 返回技能库卡（含新并入的 12 张 `technique-*`）；`ctc_decode` 在 crypto/misc 仍工作；`agent/test_skill_search.py`、`agent/categories/*/test_offline.py` 绿。
- **B**：`grep "from backend" agent/*.py`（非 test）为空；`agent/test_team_offline.py` 绿（无记忆分支不再挂 legacy 工具）；`mode()` 对未迁移库仍返回 `"legacy"`（迁移演练脚本绿）；299 个 `backend/memory` 测试绿。
- **回归**：`python agent/categories/web/test_offline.py`、`python agent/categories/crypto/test_offline.py`（假模型，无需 key）绿；`discover -s backend/memory` 全绿。

## 九、验证命令

```sh
# P1 内核回归
ODELE_DB=:memory: .venv/bin/python -m unittest discover -s backend/memory -t . -q
ODELE_DB=:memory: .venv/bin/python -m unittest backend.test_reviews -q
# agent 层离线回归（无 key）
python agent/test_team_offline.py
python agent/test_skill_search.py
python agent/categories/web/test_offline.py
python agent/categories/crypto/test_offline.py
# 依赖方向检查
grep -rn "from backend\|import backend" agent/ --include="*.py" | grep -v test
# 前端构建
(cd frontend && npm run build -- --outDir "$(mktemp -d)/ui")
```
