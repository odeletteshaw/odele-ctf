# Pwn · 独立验证设计与现行流程

[题型索引](../../../docs/design.md) · [Worker 事件](../../../docs/design/worker.md)

## 独立验证重构方案

**设计目标，尚未实施。** Pwn 自行决定输入准入、角色与节点、技能卡、工具范围、上下文、证据要求和最终判定。共享层只提供运行服务。接口与状态含义见[公共契约](../../../docs/design/category-verification.md)。

### 现有实现与差距

[模拟入口](local.py#L69) 在本题型计数，[日志分支](workflow.py#L29) 依赖共享角色调度。模拟结果分类、宿主异常和业务校验目前缺少统一的本题型结果类型。

### 目标调用链

`ProcessRecordInput → classify_record → order_events → check_terminal_state → ProcessRecordResult`

先覆盖内存模拟样例和用户已有进程日志。把模拟器返回、日志记录的退出状态和 Worker 本身异常分开存储。按是否有多条记录选择 timeline，environment 只读取有来源行号的事件。

**判定规则。** 本地按样例契约校验。日志按给定的启动、退出和顺序预期核对；记录缺行或相互冲突时待核对。记录中的异常退出可以符合预期，不能直接映射为 Worker error。

### 文件与迁移顺序

1. 在本目录新增 `pipeline.py`，实现 prepare 和 verify，分别接收不可变请求与受限运行接口。现有 [workflow.py](workflow.py) 保留为迁移期适配入口。CLI、手动、平台输入分别做来源转换，同一规则版本共用本题型判定。
2. 新增 `policy.py` 管理本题型的步骤、依赖、节点可见字段及能力范围。从 RunMemory 提取只读计数快照；把日志解析与顺序校验移入本包，不依赖模拟 Process 实例。为纯日志固定空工具集合。其它入口先保留旧版，禁止把不能识别的输入按日志判成功。
3. 新增 `verdict.py`，仅消费已核对的本次证据和可选平台回执，返回带原因及证据引用的 VerificationResult。对照旧路径离线复算后按来源切换。新路径异常时显式返回错误，禁止自动重跑旧流程。

### 与独立记忆系统的边界

建议用 `record_manifest → timeline → terminal_check` 作为可恢复的粗粒度步骤。它们属于检查点清单，条件角色仍由本题型内部调度。新增 `memory_policy.py` 只声明字段白名单、失效条件及允许用途，宿主负责签发和收回授权。详见[独立记忆系统](../../../docs/design/category-verification.md#独立记忆系统)。

只保存脱敏的阶段、事件序号和产物引用。日志替换或截断后重建时间线；进程句柄和交互状态不恢复。中断后要求新记录或人工确认，不重放进程输入。

### 检查点失效示例

同一目标下，宿主按下表登记产物引用。下表假设旧运行的三步均已确认，且能精确定位变更范围。

| 步骤 | 产物引用指向 | 变更与复核范围 |
| --- | --- | --- |
| `record_manifest` | 日志清单版本 | 输入整体替换，三步均复核 |
| `timeline` | 事件顺序记录 | 日志分行或时间解析规则变化，复核本步及后续步骤 |
| `terminal_check` | 终态对照表 | 仅调整预期退出状态，复核末步 |

[检查点接入与离线验收](../../../docs/design/category-verification.md#检查点接入与离线验收)使用这组三步名称验证恢复、重试和中断。宿主仍须核实引用可读且来源有效；该测试不验证题型业务结论。

### 新增验收条件

拟新增 `test_verification_contract.py`。正常退出、预期异常退出、缺少末行、重复行、模拟器失败分别断言；更换日志后旧结论失效；两次重试互不共享计数。

同时验证未接入记忆时可以独立完成新任务，已撤销的来源不能用于恢复，验证函数不读取其他题型状态。下方现有测试不能替代这些待实现的验收用例。

---

## 现行实现与调试

以下函数、断点与测试对应当前代码。迁移完成前，排查线上或本地行为以本节为准。

### 入口与调用链

[Worker](../../../backend/worker.py) → [accepts → run_spec](local.py) → module.make → run_fixture → pwn-setup → pwn-local → pwn-review。只覆盖 SIMULATED 中的内存对象。

[命令行](evaluate.py) 的 benchmark → _make → _solve 在模拟分支汇入 run_fixture。CLI 题单还包含真实二进制分支，下面用单元测试隔离模拟流程。

### 建议断点

| 源码位置 | 函数 | 暂停后检查 |
| --- | --- | --- |
| [local.py:62](local.py#L62) | `run_spec` | 检查 accepts 的布尔结果。手动、平台、目标或附件输入均不走本地模拟适配器 |
| [local.py:70](local.py#L70) | `run_fixture` | 要求是 Process 且没有 binary 属性，类型拒绝早于第一个阶段事件 |
| [local.py:45](local.py#L45) | `RunMemory.observe` | 只接收指定工具的结果事件。按输出前缀分为 returned、error、crashed 三个计数 |
| [local.py:87](local.py#L87) | `run_fixture` | 替身抛异常时检查 pwn-local 的 error 事件 |
| [local.py:89](local.py#L89) | `run_fixture` | 正常返回才会核对本轮结果。比较计数总和与本轮已接收的有效事件数 |

### 离线复现

在 odele-ctf 根目录执行。需要单步时，将 `-m unittest` 替换为 `-m pdb -m unittest`，输入 `b agent/categories/pwn/local.py:62`，再输入 `c`。

```sh
ODELE_DB=:memory: .venv/bin/python -m unittest agent.categories.pwn.test_local
```

[test_worker_history_and_review](test_local.py) 连续两次检查初值全为零、复盘三类计数各为 1。模拟崩溃是一个返回分类。用 test_error_stops_before_review 对照真正的 Python 异常，此时最后节点为 pwn-local/error，不能出现 pwn-review。

### 控制台手动任务与平台任务

本地 run_fixture 需要模拟 Process；控制台日志分支只处理已有记录，不生成 pwn-setup 或模拟进程计数。 先看[控制台公共调用链](../../../docs/design.md#控制台公共调用链)，下列流程从 Worker 分派开始。

#### 手动提交

`doManual → POST /api/manual → manual_solve → Session.start → _run_session → build_task → prepare_attachments`

有团队、无具名样例和远程目标、全部附件均为文档时，[build_task](../../taskbuilder.py#L129) 通过 accepts_materials 提前返回空工具列表。没有附件也满足文档条件，此时不会命中 workflow.build。 团队非空时进入 run_team → Intake.handles → [materials](workflow.py#L29)。显式空团队会走 [solve](../../../backend/worker.py#L155)，不执行材料节点。

原文模式保留换行。单行日志直接进入 environment；有附件或题面中含换行则先整理时间线。

#### 平台任务

首页可直接选择 pwn 启动平台任务。 普通平台会话经过 prepare_platform → run_team → fetch_challenge → Intake.platform → platform_direction → [selected.materials](../../team.py#L1330) → Materials.finish。取回的纯文本记录按同一条件分流。包含非文档附件时不会进入 timeline，先看 dispatch 事件或方向不一致的输入提示。

模拟用例中，按 role/start 筛选应看到 `fetch → pwn-timeline → pwn-environment`。这是[该组输入](../../test_platform_dispatch.py#L71)的预期顺序。手动材料分支没有 fetch。材料完成后直接返回，不执行通用计划。

若不满足材料条件且方向一致、输入检查通过，手动分支沿用 [build](workflow.py#L83) 的结果，平台分支才调用 [platform](workflow.py#L105)。兼容团队流程到达 [node_route](../../team.py#L1682) 时才会迭代 [stages](workflow.py#L47)。取回方向不同且无法走材料分支时会先停止。

#### 控制台断点与离线核对

| 位置 | 观察内容 |
| --- | --- |
| [team.py:1315](../../team.py#L1315) | 比较 category、direction、source.remote 和 source.documents_only，确认是否进入材料分支 |
| [workflow.py:30](workflow.py#L30) · materials | 确认存在非空记录或附件，否则发 pwn-stop |
| [workflow.py:33](workflow.py#L33) · materials | 检查 source.attachments 与换行条件。此处检查原始描述，尾部换行也计入 |
| [workflow.py:36](workflow.py#L36) · materials | 检查环境记录阶段是否因上游 blocked 而跳过 |
| [materials.py:165](../../materials.py#L165) | 对照 blocked、notes 条数与输出报告。阶段结束后仍可能没有有效结果 |

在项目根目录运行[手动测试](../../test_materials.py)和[平台模拟测试](../../test_platform_dispatch.py)。后者覆盖六个方向，调试本篇时可在 materials 内用 `run.category == "pwn"` 过滤。

```sh
ODELE_DB=:memory: .venv/bin/python -m unittest \
  agent.test_materials.MaterialTests.test_documents_do_not_construct_target_tools \
  agent.test_platform_dispatch.PlatformDispatch.test_six_actual_categories
```

### 团队编排与上下文

[run_team](../../team.py#L1209) → team_for_category → [workflow.materials](workflow.py#L29) → [Materials.read](../../materials.py#L104) → run_loop → Materials.finish。材料流程按下面的条件顺序逐个调用角色，跳过团队长的通用计划。完整分支条件见上文。

#### 成员、卡片与工具

每行先按节点同名的成员 ID 匹配，再按 kind 回退。表中列出默认名单的回退结果。以事件中的 role_id 确认实际成员，不能只看节点名。分析节点对应 analyst=True。

| 节点与调用位置 | 节点职责 | 回退条件 → 默认成员 | 固定技能卡 | 允许工具 | 分析节点 |
| --- | --- | --- | --- | --- | --- |
| [pwn-timeline](workflow.py#L34) | 日志整理员 | kind:recon → recon-pwn | [timeline.md](material_skills/timeline.md) | 无 | 否 |
| [pwn-environment](workflow.py#L36) | 环境记录员 | kind:expert → expert-pwn | [environment.md](material_skills/environment.md) | 无 | 是 |

[固定卡加载](../../materials.py#L129)直接读取表中的文件。更改团队成员的 skills 列表不会替换这些卡。工具从本次任务提供的集合中按 allowed 选择，缺项或同名重复可在模型调用前触发 error。

#### 上下文与断点

日志整理员按原始行号记录时间线，环境记录员据此解释启动与退出状态。单行无附件时，environment 直接读原始记录。这里不会在两个角色之间传递进程对象。

在 [materials.py:118](../../materials.py#L118) 核对 member 的 id，在 [第 122 行](../../materials.py#L122) 核对 selected 的名称，在 [第 134 行](../../materials.py#L134) 核对 previous 长度。条件断点可设为 `self.category == "pwn"`。用两行模拟启动与退出日志，检查第二次 read 前 notes 长度为 1。两次 selected 都应为空；若首步返回缺失标记，第二步不会发 start。

#### 兼容团队分支

若调用栈经过 [node_route](../../team.py#L1682) → [workflow.stages](workflow.py#L47)，改查[团队编排公共断点](../../../docs/design.md#团队编排公共断点)中的依赖、技能索引与节点工具。兼容测试检查重复节点不会重放同一次有状态会话。pwn-session 是阶段名，与日志材料的 timeline 不同。

[离线阶段用例](../../test_category_stages.py)使用模拟角色返回值。材料分支的测试见上一节。

```sh
ODELE_DB=:memory: .venv/bin/python -m unittest agent.test_category_stages.CategoryStages.test_session_is_not_replayed
```
