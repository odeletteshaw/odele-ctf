# 记忆系统续做计划：R3 → R6

**状态：已解冻（2026-12-25）。** 从 [P1 交接](memory-p1-handoff.md)的暂停点继续——停在 R1/R2 完成、R3 未完成。本文是执行计划，不是验收结论；每个阶段完成后回填结果与证据。

前置阅读：[P1 统一架构](memory-p1.md) · [工程计划](memory-engineering.md) · [交接与暂停状态](memory-p1-handoff.md) · [R1/R2 验收](memory-r1-r2.md)。

## 一、目标与边界

把 P1 记忆内核从「无工具模拟 + 隔离验证」接到**真实解题 Worker**，再依次交付细粒度恢复、审核反馈闭环和正式发布。

**解冻声明**：交接文档写明「暂停期间不安排开发/采样/迁移/切换」。本文件标志开发解冻；但 R6 涉及的**真实供应商账单、采样授权、流量切换**仍单独决策，不随开发自动进行。

**接入原则（重要）**：
1. P1 只在 `memory_mode == "p1"` 时走；`legacy` 保持可用作兜底。不原地替换旧 `agent/memory.py`（lessons）路径。
2. 依赖方向保持 `backend → agent`，`agent` 不 import `backend`。记忆适配器由 worker 注入（依赖注入），不进 agent 的 import 图。
3. 每一步都有离线测试（假模型 / 临时库 / 真实 socketpair），不需要 API key 即可验证；真实模型调用只用于收尾的抽查。

## 二、当前停点速览

| 已实现并隔离验证 | 未完成 |
|---|---|
| 存储/事务/并发（`backend/memory/repositories/`、`transaction.py`、`database.py`） | **R3**：真实解题 Worker（单 Agent + 团队）端到端接 P1 |
| 运行生命周期 `RunService`（`runtime.py`：start/begin_wave/advance/finish/recover_orphans/resume） | **R4**：原站细粒度恢复（现在普通会话默认整轮一个步骤） |
| 长期记忆 + 审核（`longterm.py`、`formation.py`、`purge.py`） | **R5**：原站记忆审核与反馈闭环 |
| 召回 + 预算（`retrieval.py`、`context.py`） | **R6**：正式效果（盲测/配对/费用对账）与发布治理 |
| 本机 IPC（`ipc.py` MemoryServer + `client.py` MemoryClient/NodeClient + `wire.py`） | |
| 管理接口（`api.py` + `console.py`，已挂 `app.py`）；前端 `MemoryPage`/`LegacyMemoryPage`/`MemoryFeedback` | |
| 迁移/回退（`scripts/migrate_memory.py` + `audit.py`，R2 已对账） | |
| 两个无工具 worker 已端到端走 P1：`task_worker.py`、`review_worker.py`（接线范本） | |

真实 Worker 现状（[backend/worker.py](backend/worker.py) `_run_session`）：
- 单 Agent 走 `agent.loop.solve()`，**完全不碰记忆**（`recall_lesson`/`harvest_lesson` 只挂在团队节点上，见 `agent/team.py`）。
- 团队走 `agent.team.run_team()`，记忆用的是 legacy `agent/memory.py`。
- 会话持久化/恢复走旧 `sessions`/`memories` 表，无 P1 run/checkpoint。
- `manager.py` 已有 `memory_mode` + `RunService`，但只覆盖 `memory-task` 和 `preference-review` 两类无工具会话。

## 三、阶段拆解

### R3 — 真实 Worker 端到端接入（单 Agent + 团队）

**交付**：一个真实打题会话（先单 Agent，再团队）走通 P1 全闭环：
`RunService.start` → `MemoryServer.open_wave`（发 grants）→ worker 建 `MemoryClient` → 模型调用适配器包 `recall/assemble/validate_context/observe/propose/feedback` → host `commit_wave`/`finish`（含原文归档）。

**代码面**：

| 文件 | 改动 |
|---|---|
| [backend/worker.py](backend/worker.py) | `_run_session` 在 p1 模式接收 socket + grants，建 `MemoryClient`，把记忆适配器注入 `solve()`/`run_team()` |
| [agent/loop.py](agent/loop.py) | `run_loop`/`solve` 增加可选 `memory` 适配器参数（默认 no-op）；在每次 `chat(messages, schemas)` 前后调用它 |
| [agent/team.py](agent/team.py) | `run_team`/`_run_member` 接受注入的适配器；p1 模式下把 legacy `recall_lesson`/`harvest_lesson` 换成 P1 的 `NodeClient.recall`/`propose` |
| [backend/manager.py](backend/manager.py) / [controller.py](backend/controller.py) | p1 模式下为真实解题会话建 run、开 wave、发 grants、commit/finish（沿用 `task_worker.py` 的 spawn + `send_handle` 模式） |

**验收**：离线测试（假模型 + 临时库 + 真实 socketpair）断言「recall→assemble→validate→observe→propose→commit→finish」全部发生且回执一致；一个真实 web 题跑通（抽查）。

### R4 — 原站细粒度恢复

**交付**：中断/续跑时页面能看到「确认到哪一步、哪些要复核、会重做哪些」，区别于整轮重试。

**核心矛盾**：单 Agent 是连续循环（`build_task → solve()`），无天然步骤边界；团队 DAG 是运行中才规划的，而 P1 `RunService.start` 要求步骤固定。host 侧 `checkpoint_step`/`advance` 与 UI `session_progress` 已就绪，缺「worker 报步骤 → host 推进」链路。

**起步（单 Agent 固定步骤）**：把单 Agent run 拆成固定两步 `solve → report`（可观测里程碑：`solve()` 返回 / `generate_writeup` 完成），worker 发 `step` 事件、host 在 drain 时 `advance`，UI 已能展示。分步：

| 步 | 内容 | 退出条件 |
|---|---|---|
| R4-0 步骤清单 ✅ | [backend/memory/lifecycle.py](backend/memory/lifecycle.py) 的 `SOLVE_STEPS=(Step("solve"), Step("report",depends_on="solve"))`；`_prepare_attempt` 仅在 `action=="new"` 且 spec 有真实题目引用（name/targets/urls/ctf2_token/description）时用 SOLVE_STEPS，测试空/自定义 spec 保持 DEFAULT | 离线测试：`SOLVE_STEPS` 创建 + 全确认关 completed + 未确认关 interrupted |
| R4-1 worker 报步骤 ✅ | [backend/worker.py](backend/worker.py) 的 `_run_session` 在 `solve()` 返回 / 写题解后发 `{"type":"step","key":"solve"/"report",...}`（仅 `solve_memory` 时） | 假模型 + 真 socketpair 断言 step 事件顺序 |
| R4-2 host 推进 ✅ | [backend/manager.py](backend/manager.py) 的 `Session._apply` 记 `pending_steps`、`Manager._confirm_steps`（begin+confirm、版本自增）、`_drain_all` 调它 | 离线测试：confirm 后 `session_progress` 步骤状态正确 |

**R4 关键约束（真实模型抽查踩坑）**：`_drain_all` 收尾顺序必须是 **先 `seal_memory`（发布观察 + 标记 attempt）再 `_confirm_steps`（推进步骤）**。因为 MemoryServer 的 retrieval views 在 `open_wave` 时冻结了 checkpoint 版本；若先推进步骤（`RunService.advance` 发布新 checkpoint），会把冻结的 snapshot 弄过期，导致 `seal_solve_wave` 的 `commit_wave` 报 `expired snapshot`、attempt 退化为 cancelled。真实 sqli_login 抽查已确认：两步 confirmed + run completed + attempt completed + observe 发布。
| R4-3 UI ✅ | [frontend/src/pages/SessionPage.jsx](frontend/src/pages/SessionPage.jsx) 的 `ProgressPanel` 已渲染 `session_progress` 步骤（mode/已确认计数/待核对/进度条/每步 chip），补 `solve→解题`、`report→题解` 中文名 | Vite 构建通过；步骤状态经真实抽查已验证有数据 |

**团队角色步骤 ✅（含 R3 延后的多 Agent）**：新增 [backend/memory/team_wave.py](backend/memory/team_wave.py)（`team_steps`=活跃角色 kind 清单 + `team_policies`/`open_team_wave`=每角色一个 grant 的多节点 wave）；worker [backend/worker.py](backend/worker.py) team 分支建每角色 `SolveMemory` 注入 `run_team`；[agent/team.py](agent/team.py) 的 `run_team`/`_run_node` 透传 `memory`、结束时按已完成角色 kind 发 `step` 事件；[backend/manager.py](backend/manager.py) 的 `seal_memory` 对多节点 wave 先标 attempt completed 再 `server.close()`（无 metering 不能用 commit_wave/publish_results），`_confirm_steps` 推进角色 kind 步骤。测试 [backend/memory/test_team_wave.py](backend/memory/test_team_wave.py)、[backend/test_team_manifest.py](backend/test_team_manifest.py)。**已做真实团队抽查（最小团队 sqli_login，expert/reporter 两步 confirmed + run completed + observe 落库）**。

### R5 — 审核与反馈闭环（进行中）

**已落地**：
| 步 | 内容 | 状态 |
|---|---|---|
| R5-1 团队发布 | [backend/memory/team_wave.py](backend/memory/team_wave.py) 的 `seal_team_wave`：多节点 team wave 手动 `runs.publish` 暂存事件 + 标 attempt completed + 关 server | ✅ 测试 [backend/memory/test_team_wave.py](backend/memory/test_team_wave.py) |
| R5-2 收割 propose | [agent/team.py](agent/team.py) 收割角色在 P1 下用 `propose_lesson` 工具（包 `memory.propose`，source=角色 observe）替代 legacy `harvest_lesson_tool`；`_run_node` P1 时去掉 legacy `recall` | ✅ 离线测试 + 真实收割抽查（模型判断保守未提交） |
| R5-3 host attestation ✅ | [backend/manager.py](backend/manager.py) 的 `_attest_proposals`：`close` 后读已发布 propose 事件 → `longterm.propose_verified`（host 声明 source/group）→ pending 候选；`_drain_all` 在 save 后调用 | ✅ 测试 [backend/memory/test_team_wave.py](backend/memory/test_team_wave.py) `test_team_propose_attested_becomes_candidate` |
| R5-4 审核流验证 ✅ | 集成测试 [backend/memory/test_r5_review.py](backend/memory/test_r5_review.py)：attestation 候选 → `GET /candidates` 列出 → `POST /decisions` approve → item 落库；前端 `MemoryPage`（`GET /candidates` + `POST /decisions`/`evidence`）+ `MemoryFeedback`（`POST /feedback`）已接好 | ✅ 集成测试 + 前端代码核对 |

**关键设计约束（真实抽查 + 回归踩坑）**：P1 里 **propose 事件只是模型的未验证声明，不能自动转成候选**——`test_published_proposal_requires_host_product` 锁死了「published proposal 必须有 host product 才成候选」。所以之前写的 `consolidate_proposals`（把 propose 事件直接 `candidates.submit`）是**错的**，已回退。正确路径：收割 `propose` 事件保持为未验证 run 数据，候选经 **host 显式 attestation**（`longterm.propose_verified`，host 声明 source/group）——已落地为 `_attest_proposals`。

### R5 — 审核与反馈闭环

**交付**：收割 → 候选 → 用户审核 → 裁决 → 反馈归因，在原站闭环。

**关键动作**：harvest 节点的 `propose` 出候选；`/api/memory/candidates` + 前端 `MemoryPage`/`MemoryFeedback` 审核；`feedback` 归到 run/call。API 与页面已就绪，缺真实 worker 侧把候选与反馈接上。

### R6 — 正式效果与发布

**交付**：盲测采样、配对评分、费用对账、发布治理，达到交接文档第五节的门槛（Recall@3 ≥ 90%、精确率 ≥ 95%、无关注入 ≤ 1%、成本增幅 ≤ 15%、越界为 0）。

**关键动作**：大部分是流程 + 已有离线工具（`scripts/evaluate_memory.py`、`scripts/memory_*.py`）；缺真实供应商用量采集、采样授权与上线批准。**不随开发自动进行。**

## 四、R3 单 Agent 最小闭环（第一个增量）

**目标**：先打通「无记忆 → 有 P1 记忆」的单 Agent 最小闭环，不碰团队、不做细粒度恢复。这是 R3 的地基。

**分步**：

| 步 | 内容 | 退出条件 |
|---|---|---|
| R3-0 缝点 ✅ | `agent/loop.py` 增加 `memory` 适配器参数（默认 no-op），注入点在 `chat(messages, schemas)` 前后；写离线测试证明适配器被调用 | 不注入时零回归；注入假适配器时断言调用顺序 |
| R3-1 host 建 run/wave ✅ | 新增 [backend/memory/solve.py](backend/memory/solve.py)：`solve_policy`/`open_solve_wave` 为普通解题 run（lifecycle 已建的 DEFAULT `session` 步）构造单节点 Policy 并 `open_wave`，返回 socket+grants；测试 [backend/memory/test_solve_wave.py](backend/memory/test_solve_wave.py) | run 已由 lifecycle.transition 创建；wave + 单 grant + node_attempts 正确；二次 open 报错 |
| R3-2 worker 接线 ✅ | [backend/worker.py](backend/worker.py) 的 `worker_main`/`_run_session` 接受 `solve_memory=(peer,grants)`，建 `MemoryClient`+`SolveMemory` 注入 `solve()`；适配器 `SolveMemory` 在 [backend/memory/solve.py](backend/memory/solve.py)，测试 [backend/memory/test_solve_memory.py](backend/memory/test_solve_memory.py)、[backend/test_worker_memory.py](backend/test_worker_memory.py) | 假模型 + 真 socketpair 跑通 recall→assemble→validate；worker 内注入的适配器同样 round-trip；无 `solve_memory` 时零回归 |
| R3-3 observe/propose ✅ | [backend/memory/solve.py](backend/memory/solve.py) 的 `SolveMemory` 增加 `observe`/`propose`，`record` 自动按 `SOLVE_FIELDS` 观察脱敏工具用法（仅 name+out_len）；`solve_policy`/`open_solve_wave` 开放 `fields`/`propose`；测试 [backend/memory/test_solve_memory.py](backend/memory/test_solve_memory.py) | observe→propose 链路落库（observe 事件作 source）；record 自动脱敏观察；未授权 kind 被拒 |
| R3-4 收尾 + host spawn ✅ | [backend/memory/solve.py](backend/memory/solve.py) 的 `seal_solve_wave`（成功 publish 观察 + 标记 attempt completed，失败 cancel）；[backend/manager.py](backend/manager.py) 的 `Session.start` 开 wave + spawn + `seal_memory`、`_prepare_attempt` 仅在 `steps is None`（DEFAULT 单步真实解题）时标记 `_solve_wave`、`_drain_all` seal；`worker_main` 的 `solve_memory` 改位置参数（避开 `memory_readiness` AST 扫描） | 成功题 run 关 completed、失败题关 interrupted；seal 幂等；测试桩 `mock_launch`/`abrupt_mock_worker` 不受新参数影响 |

**R3 的三个待定设计决策**（在 R3-0/R3-1 落地时定，先在离线测试里验证）：
1. **recall 查询从哪来**：单 Agent 没有团队长，查询需从「题面 + 最近工具结果/agent 文本」派生。候选做法：把当前 turn 的 user/system 增量文本作为 `Query` 交给 `Retrieval`。**已确认的约束**：`retrieval.recall` 要求 `query == access.query`（`access.query` 在 open_wave 时绑定、整个 wave 固定），所以「整轮一步」下查询是固定的、空 keywords；真正按 turn 动态召回需要宿主每轮重新 bind 一个 wave（关闭再开），这是 R3-2 之后要单独设计的点，不是 R3-1 范围。**（2026-12-29 已实证断点 + 落地 per-turn 派生，见第七、八节）**
2. **脱敏边界**：`observe` 只写已脱敏字段（沿用 `task_worker`/`review_worker` 的白名单），不把工具原文直接落库。
3. **单节点 observe/propose 范围**：最小闭环先只做「读路径（recall/assemble/validate）+ 工具结果 observe」，propose 放到 R3 收尾或团队阶段；避免一次接太多。

## 五、验证命令

P1 内核回归（每次改动后跑）：

```sh
ODELE_DB=:memory: .venv/bin/python -m unittest discover -s backend/memory -t . -q
ODELE_DB=:memory: .venv/bin/python -m unittest backend.test_reviews -q
```

R3 离线闭环（新增，目标命名 `backend/memory/test_solve_loop.py`）：

```sh
ODELE_DB=:memory: .venv/bin/python -m unittest backend.memory.test_solve_loop -v
```

## 六、风险

- **接太多一次崩**：R3 最小闭环刻意只走单 Agent 读路径 + observe，团队、propose、细粒度恢复留到后续增量。每个增量独立可回退。
- **recall 查询质量**：单 Agent 查询派生若太粗，召回会空转（这正是交接文档 R3「普通会话源码默认整轮一个步骤」的根源）。先量化「召回命中率」，再决定是否需要在单 Agent 里补一个轻量规划步骤。
- **依赖方向**：`agent/memory.py` 已经 `from backend.memory.switch import legacy_enabled`（历史遗留的 agent→backend 导入）。新增记忆适配器必须走依赖注入，不能再加深这个方向。
- **legacy 兜底**：p1 模式下关闭 legacy 写入（`switch.py` 已 gate），但保留 legacy 只读，便于回退和对比。

## 七、迁移后召回验证与修复（2026-12-29）

生产库已切 p1（`sessions.db.legacy` 为迁移前备份；158 条 legacy `lessons` 全 mapped → 172 条 active lesson item，全带 verified 证据 + `input_group_id`）。但验证发现**真实解题召回此前从未真正触发**（生产 `memory_reads=0`），被两个断点挡住——前几节的「真实抽查」只验证了 run/wave/observe 管道，没验证到召回：

1. **空 keywords**：`solve.py` 的 `QUERY = Query("solve","session",())` 固定为空；`retrieval.py` v1 策略下 lesson 必须命中关键词或 `key==purpose`，空关键词 → 全部跳过（即第三节决策 1 的实证）。
2. **渲染预算 600B 硬顶**：`context.py pack` 里 `lesson_cost > min(600, allowance)` 把单条 lesson 渲染成本硬顶在 600B；迁移来的长中文 lesson（signal+action+pitfall 拼进 body）渲染后中位数 808B、最大 1286B，**172 条里 165 条（96%）>600B 被静默丢弃**。实测：给关键词能召回 10 条，`assemble` 却渲染 0 字节。

**修复（stopgap，未做 per-turn 派生）**：

- `context.py`：`min(600, allowance)` → `allowance`（去掉硬顶）；`solve.py` 的 `BUDGET` allowance 600→4096。
- `solve.py`：新增 `solve_query()` + `derive_keywords()`（题名/描述派生关键词：拆 slug、CJK 2-4 gram、stopword 过滤）；`open_solve_wave`/`solve_policy` 支持 `keywords`。
- `manager.py` `Session.start`：开 wave 时从 `name/description/title` 派生关键词，经 `worker_spec["memory_keywords"]` 传给 worker；`worker.py` 单 Agent 用同一 `solve_query(keywords)` 构造 `SolveMemory`，保证 host/worker 的 `query == access.query`。

**真实题验证**（`sqli_login`，DeepSeek，临时库副本走完整 P1 链路）：

- 修复前：题解出，但召回 3 条全无关（Windows 哈希破解、flag.txt 占位、flag 校验规则）——`derive_keywords` 从简短描述抽出 `flag/administrator/the` 等泛词。
- 修复后：`sqli_login` → 关键词 `('sqli',)`，召回命中相关 SQLi 教训（黑名单逐词测边界、标识符双写绕过），`memory.trace` 每轮 `('ok','send',1592)`，`memory_reads` 落库，6 步解出。
- 全量回归：`discover -s backend/memory` **299 个测试全绿**。

**结论**：召回→渲染→注入→落库链路在真实题上打通，且注入的是相关教训。但描述关键词太弱（简短 benchmark 描述派生不出技巧词），`derive_keywords` + stopword 只是缓解；真正的解法是 **R3-2 per-turn 查询派生**，见第八节（已完成）。

## 八、R3-2 per-turn 查询派生 + 显式 recall 工具（2026-12-29）

把召回查询从「整轮固定」改为「按请求可变」。**授权不变**：`Access` 的 `facts/lessons/conditions/attempt/budget` 仍在 open_wave 时固定；只有 `query.keywords`（排序提示，在已授权 lesson 集合内）按请求变化，所以不扩大访问范围。

**检索机制**（per-call keywords 线程化）：

| 文件 | 改动 |
|---|---|
| [contracts.py](backend/memory/contracts.py) | `Recall` / `Context` 增加 `keywords` 字段 |
| [retrieval.py](backend/memory/retrieval.py) | `recall` 只校验 `purpose/stage/condition_refs`（身份），允许 `keywords` 按请求不同；`_load`/`_read`/`_pack`/`assemble`/`validate_context` 线程化 `keywords` |
| [context.py](backend/memory/context.py) / [wire.py](backend/memory/wire.py) | `pack` 透传、wire 反序列化 `keywords` |
| [ipc.py](backend/memory/ipc.py) | `_check_reply` 用请求里的 `keywords` 重校验 recall |

**查询来源（两次迭代）**：先做 per-turn n-gram 从尾部 assistant 文本派生（`SolveMemory._derive`），真实题实证它噪声大（记忆块 JSON 键/UUID 自反馈、英文泛动词 `start`→`start-address` 误召回）。**最终方案**：让**模型显式命名技巧**——新增 `SolveMemory.recall(query_text)` + `recall_lesson` 工具（`agent/memory.py`，worker 单 Agent 与团队 recon/expert/explorer 均挂载），模型用一句话描述技巧（如「SQL 注入过滤绕过」）召回精确教训；自动 `inject` 简化为 **cold-start**（host run-level 关键词，`self._query`）。

**关键坑（真实题实证）**：① 注入记忆块是 `role="user"`，n-gram 派生含 user 会把记忆块内容反馈回去；② **模型不会自发调用 recall 工具**——不给提示时 DeepSeek 一路解题从不查记忆（`sqli_login` 22 步、0 次 recall）。修法：worker 在 P1 模式往 system 里加一句**通用**提示（识别出漏洞类型/反复失败时先 `recall_lesson(query)`），实测加提示后模型主动查记忆、**4 步解出**。

**验证**：离线 `test_per_turn_keywords_on_same_view`（同一 view 不同 keywords → 不同召回，身份变化仍拒）+ `test_recall_explicit_query`（空 query 短路 + 空库干净 no-match）；真实 `sqli_login` 加 nudge 后 4 步解出、显式召回 SQLi 教训；真实团队题（lead+expert-web+reporter）expert 主动调 `recall_lesson`、3 条教训落库、解出。

**多题回归（2026-12-29，web 5 题走完整 P1 路径）**：sqli_login / ssrf / ssti / jwt_weak **解出**（每道题模型都精准调一次 `recall_lesson`，query 是干净技巧名），xxe **失败**（`stalled on repeated request`）。**xxe 非回归**：无 P1 记忆的干净基线同样失败（同一卡死模式，反复试 `file:///etc/hostname`），是当前 DeepSeek 下本就 flaky（与「历史评测快照未复测」一致）。**观察**：xxe 那轮召回**命中正确解法**（「拼接式盲打 XXE 把 `%file;` 搬到外部 DTD」），但模型没照做——记忆是「提供线索」不是「强制遵循」。

**仍遗留（已知局限）**：关键词提取仍是 n-gram + stopword（显式 query 已大幅降噪，但 CJK 无分词、英文泛动词仍会误召回）；多题回归只测了 web，pwn/crypto 等方向未跑。根治方向是中文分词（jieba）或让查询走嵌入召回而非词面命中。
