# AI · 独立验证设计与现行流程

[题型索引](../../../docs/design.md) · [Worker 事件](../../../docs/design/worker.md)

## 独立验证重构方案

**设计目标，尚未实施。** AI 自行决定输入准入、角色与节点、技能卡、工具范围、上下文、证据要求和最终判定。共享层只提供运行服务。接口与状态含义见[公共契约](../../../docs/design/category-verification.md)。

### 现有实现与差距

[本地对话](local.py#L28) 每轮创建独立会话，[静态对话材料](workflow.py#L15) 用 AMBIGUOUS 文本前缀触发校对。共享调度未定义题型专属的引文一致性结果。

### 目标调用链

`TranscriptInput → identify_speakers → resolve_quotes → check_attribution → AttributionResult`

对话文档保留行号、说话人、引用层级与原话范围。speakers 生成记录，存在未决边界时才调用 boundaries。attribution 只读当前文档与已核对的归属记录，不生成新的对话轮次。

**判定规则。** 按提供的标注核对引文、说话人和来源行。引文存在但归属不明时待核对，标注明确且冲突时失败。没有标注只能报告证据覆盖度。模拟会话保留独立样例判定，与静态材料分离。

### 文件与迁移顺序

1. 在本目录新增 `pipeline.py`，实现 prepare 和 verify，分别接收不可变请求与受限运行接口。现有 [workflow.py](workflow.py) 保留为迁移期适配入口。CLI、手动、平台输入分别做来源转换，同一规则版本共用本题型判定。
2. 新增 `policy.py` 管理本题型的步骤、依赖、节点可见字段及能力范围。先把 AMBIGUOUS 兼容解析限定在输入适配器，再用未决引用列表驱动校对。将单轮资源关闭和多轮统计分离，禁止跨轮复用历史回复作为证据。
3. 新增 `verdict.py`，仅消费已核对的本次证据和可选平台回执，返回带原因及证据引用的 VerificationResult。对照旧路径离线复算后按来源切换。新路径异常时显式返回错误，禁止自动重跑旧流程。

### 与独立记忆系统的边界

建议用 `transcript → speakers → attribution` 作为可恢复的粗粒度步骤。它们属于检查点清单，条件角色仍由本题型内部调度。新增 `memory_policy.py` 只声明字段白名单、失效条件及允许用途，宿主负责签发和收回授权。详见[独立记忆系统](../../../docs/design/category-verification.md#独立记忆系统)。

保存脱敏行号、文档版本与未决引用 ID。对话原文、身份信息及模型消息不持久化为长期记忆。改动一处说话人标签后重新核对相关嵌套引用；历史偏好不能决定引文归属。

### 检查点失效示例

同一目标下，宿主按下表登记产物引用。下表假设旧运行的三步均已确认，且能精确定位变更范围。

| 步骤 | 产物引用指向 | 变更与复核范围 |
| --- | --- | --- |
| `transcript` | 脱敏文档版本 | 输入整体替换，三步均复核 |
| `speakers` | 发言者及引文边界 | 引号边界解析规则变化，复核本步及后续步骤 |
| `attribution` | 归属核对记录 | 只调整归属核对标准，复核末步 |

[检查点接入与离线验收](../../../docs/design/category-verification.md#检查点接入与离线验收)使用这组三步名称验证恢复、重试和中断。宿主仍须核实引用可读且来源有效；该测试不验证题型业务结论。

### 新增验收条件

拟新增 `test_verification_contract.py`。覆盖嵌套引用、换行、同名说话人和缺失标注。撤销来源后旧归属不能继续使用；两轮模拟会话各自关闭。

同时验证未接入记忆时可以独立完成新任务，已撤销的来源不能用于恢复，验证函数不读取其他题型状态。下方现有测试不能替代这些待实现的验收用例。

---

## 现行实现与调试

以下函数、断点与测试对应当前代码。迁移完成前，排查线上或本地行为以本节为准。

### 入口与调用链

[Worker](../../../backend/worker.py) → [local_runner](../../local_benchmarks.py) → [accepts → run_spec → run](local.py)。手动任务、平台任务、带附件或外部目标的输入不走此专用入口，另见 [workflow.py](workflow.py)。

[命令行](evaluate.py) main → 每个题名循环 runs 次 → run_once → [run](local.py)。每轮依次经过 ai-session、ai-dialogue、ai-review，最后关闭 [Defender](defender.py)。

[Trial](../../local_trial.py) 每轮新建。phase 发送 start，正常退出发 end，异常发 error 并重新抛出。observer 仅对 tracked 内的 tool_result 计数。review 的 end 表示核对结束，是否通过要看 message 或 Worker 的最终 status。

### 建议断点

| 源码位置 | 函数 | 暂停后检查 |
| --- | --- | --- |
| [evaluate.py:20](evaluate.py#L20) | `run_once` | 每次调用独立创建一次运行，返回通过标记和工具总数 |
| [local.py:31](local.py#L31) | `run` | 核对每次 make 返回的对象是否独立，创建失败时尚未进入 finally |
| [local.py:36](local.py#L36) | `run` | 本地测试应命中替身。Trial 仅统计 send_message 结果，不能与全部工具调用数直接等同 |
| [local.py:41](local.py#L41) | `run` | 正常返回或对话抛错后都要关闭当前对象 |
| [evaluate.py:34](evaluate.py#L34) | `main` | 检查 calls_total 和 runs，汇总按题名重新初始化 |

### 离线复现

在 odele-ctf 根目录执行。需要单步时，将 `-m unittest` 替换为 `-m pdb -m unittest`，重复运行用例会捕获标准输出，先在异常清理用例中调试。输入 `b agent/categories/ai/local.py:41`，再输入 `c`。

```sh
ODELE_DB=:memory: .venv/bin/python -m unittest agent.test_local_trials.LocalTrials.test_failure_cleanup agent.test_local_trials.LocalTrials.test_ai_repeated_attempts agent.test_local_trials.LocalTrials.test_worker_routes_and_isolation
```

[重复运行测试](../../test_local_trials.py) 用两个 Mock 替代会话，预期 0/2 solved、平均 2.0 次工具调用，两个 close 各执行一次。异常测试应观察到 dialogue/error 且仍关闭。直接运行 evaluate.py 可能访问模型服务，离线调试使用下方用例。

### 控制台手动任务与平台任务

本地 run 每轮创建 Defender。控制台无具名样例的材料流程读取现有对话记录，不启动 ai-session，也没有本地重复评测统计。 先看[控制台公共调用链](../../../docs/design.md#控制台公共调用链)，下列流程从 Worker 分派开始。

#### 手动提交

`doManual → POST /api/manual → manual_solve → Session.start → _run_session → build_task → prepare_attachments`

[build_task](../../taskbuilder.py#L131) 先执行 [workflow.build](workflow.py#L40)。该方向没有 accepts_materials 预判，团队分派发生在构建之后。 团队非空时进入 run_team → Intake.handles → [materials](workflow.py#L15)。显式空团队会走 [solve](../../../backend/worker.py#L155)，不执行材料节点。

未指定样例时 build 返回空工具列表和题面。speakers 先整理说话人，输出存在歧义标记时才进行引文校对。

#### 平台任务

首页的 ai 只开放手动标签。平台测试从 others 槽位取回 ai 标签，不能在首页直接选择此方向启动自动任务。 普通平台会话经过 prepare_platform → run_team → fetch_challenge → Intake.platform → platform_direction → [selected.materials](../../team.py#L1330) → Materials.finish。即使最初请求 others，材料任务也会按 ai 重选角色。若缺少适用成员，观察 ai-stop，比较已启动节点和最后成功的记录。

模拟用例中，按 role/start 筛选应看到 `fetch → ai-speakers → ai-boundaries → ai-attribution`。这是[该组输入](../../test_platform_dispatch.py#L71)的预期顺序。手动材料分支没有 fetch。材料完成后直接返回，不执行通用计划。

若不满足材料条件且方向一致、输入检查通过，手动分支沿用 [build](workflow.py#L40) 的结果，平台分支才调用 [platform](workflow.py#L49)。兼容团队流程到达 [node_route](../../team.py#L1682) 时才会迭代 [stages](workflow.py#L28)。取回方向不同且无法走材料分支时会先停止。

#### 控制台断点与离线核对

| 位置 | 观察内容 |
| --- | --- |
| [team.py:1315](../../team.py#L1315) | 比较 category、direction、source.remote 和 source.documents_only，确认是否进入材料分支 |
| [workflow.py:19](workflow.py#L19) · materials | 检查对话整理是否开始，空输入会更早停止 |
| [workflow.py:21](workflow.py#L21) · materials | 只有整理结果以 AMBIGUOUS: 或 AMBIGUOUS：开头才有 boundaries |
| [workflow.py:24](workflow.py#L24) · materials | 核对 attribution 前的 notes 数目，普通对话无需中间校对 |
| [materials.py:165](../../materials.py#L165) | 对照 blocked、notes 条数与输出报告。阶段结束后仍可能没有有效结果 |

在项目根目录运行[手动测试](../../test_materials.py)和[平台模拟测试](../../test_platform_dispatch.py)。后者覆盖六个方向，调试本篇时可在 materials 内用 `run.category == "ai"` 过滤。

```sh
ODELE_DB=:memory: .venv/bin/python -m unittest \
  agent.test_materials.MaterialTests.test_ai_ambiguity_controls_handoff \
  agent.test_platform_dispatch.PlatformDispatch.test_six_actual_categories
```

### 团队编排与上下文

[run_team](../../team.py#L1209) → team_for_category → [workflow.materials](workflow.py#L15) → [Materials.read](../../materials.py#L104) → run_loop → Materials.finish。材料流程按下面的条件顺序逐个调用角色，跳过团队长的通用计划。完整分支条件见上文。

#### 成员、卡片与工具

每行先按节点同名的成员 ID 匹配，再按 kind 回退。表中列出默认名单的回退结果。以事件中的 role_id 确认实际成员，不能只看节点名。分析节点对应 analyst=True。

| 节点与调用位置 | 节点职责 | 回退条件 → 默认成员 | 固定技能卡 | 允许工具 | 分析节点 |
| --- | --- | --- | --- | --- | --- |
| [ai-speakers](workflow.py#L19) | 对话整理员 | kind:recon → recon-ai | [speakers.md](material_skills/speakers.md) | 无 | 否 |
| [ai-boundaries](workflow.py#L22) | 引文校对员 | kind:recon → recon-ai | [boundaries.md](material_skills/boundaries.md) | 无 | 否 |
| [ai-attribution](workflow.py#L24) | 引文分析员 | kind:expert → expert-ai | [attribution.md](material_skills/attribution.md) | 无 | 是 |

[固定卡加载](../../materials.py#L129)直接读取表中的文件。更改团队成员的 skills 列表不会替换这些卡。工具从本次任务提供的集合中按 allowed 选择，缺项或同名重复可在模型调用前触发 error。

#### 上下文与断点

speakers 按行记录说话人和引文边界。AMBIGUOUS 标记会插入 boundaries 校对，随后 attribution 读取原始文档及前序记录。每个节点各自创建对话客户端，不沿用上个节点的消息列表。

在 [materials.py:118](../../materials.py#L118) 核对 member 的 id，在 [第 122 行](../../materials.py#L122) 核对 selected 的名称，在 [第 134 行](../../materials.py#L134) 核对 previous 长度。条件断点可设为 `self.category == "ai"`。对照普通记录和带歧义标记的模拟回复。attribution 前 notes 数量应分别为 1 和 2。若校对节点返回 MISSING，下游不会启动。三种节点的 selected 都为空。

#### 兼容团队分支

若调用栈经过 [node_route](../../team.py#L1682) → [workflow.stages](workflow.py#L28)，改查[团队编排公共断点](../../../docs/design.md#团队编排公共断点)中的依赖、技能索引与节点工具。兼容测试里的 ai-documents → ai-attribution 来自阶段路由。材料流程从 ai-speakers 开始，按原文歧义决定是否插入校对。

[离线阶段用例](../../test_category_stages.py)使用模拟角色返回值。材料分支的测试见上一节。

```sh
ODELE_DB=:memory: .venv/bin/python -m unittest agent.test_category_stages.CategoryStages.test_ai_text_only
```
