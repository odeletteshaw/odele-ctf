# Reverse · 独立验证设计与现行流程

[题型索引](../../../docs/design.md) · [Worker 事件](../../../docs/design/worker.md)

## 独立验证重构方案

**设计目标，尚未实施。** Reverse 自行决定输入准入、角色与节点、技能卡、工具范围、上下文、证据要求和最终判定。共享层只提供运行服务。接口与状态含义见[公共契约](../../../docs/design/category-verification.md)。

### 现有实现与差距

[本地入口](local.py#L29) 持有编译产物，[说明与样例分支](workflow.py#L21) 根据文本前缀触发 compare。两个流程中的同名阶段没有统一的样例身份与引用约束。

### 目标调用链

`ExampleInput → register_examples → compare_examples → check_claims → ExampleResult`

为用户提供的公开输入输出建立有序样例表。每条记录含样例 ID、说明版本、预期和实际输出引用。用结构化样例数控制是否需要 compare，behavior 只接收与结论有关的样例。

**判定规则。** 已知样例逐项比较，明确不相符才记 failed；同一输入有冲突预期或只有描述时保留冲突并待核对。通过只覆盖已给样例。编译成功与样例一致性分别记录。

### 文件与迁移顺序

1. 在本目录新增 `pipeline.py`，实现 prepare 和 verify，分别接收不可变请求与受限运行接口。现有 [workflow.py](workflow.py) 保留为迁移期适配入口。CLI、手动、平台输入分别做来源转换，同一规则版本共用本题型判定。
2. 新增 `policy.py` 管理本题型的步骤、依赖、节点可见字段及能力范围。本地先把产物存在性检查与结果核对拆开。说明分支保留旧 MULTIPLE 标记的输入适配，迁移到结构化记录后删除文本控制分支。样例核对不加载或执行附件。
3. 新增 `verdict.py`，仅消费已核对的本次证据和可选平台回执，返回带原因及证据引用的 VerificationResult。对照旧路径离线复算后按来源切换。新路径异常时显式返回错误，禁止自动重跑旧流程。

### 与独立记忆系统的边界

建议用 `example_set → comparison → claims` 作为可恢复的粗粒度步骤。它们属于检查点清单，条件角色仍由本题型内部调度。新增 `memory_policy.py` 只声明字段白名单、失效条件及允许用途，宿主负责签发和收回授权。详见[独立记忆系统](../../../docs/design/category-verification.md#独立记忆系统)。

记录公开样例编号、版本和比较摘要引用，不保存二进制、临时目录或完整输入输出。单条预期更改后撤销关联比较和结论，缺少持久样例时重新登记。

### 检查点失效示例

同一目标下，宿主按下表登记产物引用。下表假设旧运行的三步均已确认，且能精确定位变更范围。

| 步骤 | 产物引用指向 | 变更与复核范围 |
| --- | --- | --- |
| `example_set` | 公开样例集版本 | 输入整体替换，三步均复核 |
| `comparison` | 逐项对照记录 | 样例对齐规则变化，复核本步及后续步骤 |
| `claims` | 样例覆盖结论 | 仅变更报告中需核对的声明集合，复核末步 |

[检查点接入与离线验收](../../../docs/design/category-verification.md#检查点接入与离线验收)使用这组三步名称验证恢复、重试和中断。宿主仍须核实引用可读且来源有效；该测试不验证题型业务结论。

### 新增验收条件

拟新增 `test_verification_contract.py`。覆盖单样例、多样例、同输入冲突、缺失预期；改变样例顺序不得改变逐项结论；清理临时目录后不能仅凭旧路径恢复。

同时验证未接入记忆时可以独立完成新任务，已撤销的来源不能用于恢复，验证函数不读取其他题型状态。下方现有测试不能替代这些待实现的验收用例。

---

## 现行实现与调试

以下函数、断点与测试对应当前代码。迁移完成前，排查线上或本地行为以本节为准。

### 入口与调用链

[命令行](evaluate.py) → [evaluate_local](../../local_trial.py) → benchmark → attempt → run。[Worker](../../../backend/worker.py) → [local_runner](../../local_benchmarks.py) → [accepts → run_spec → run](local.py)。手动任务、平台任务、带附件或外部目标的输入不走此专用入口，另见 [workflow.py](workflow.py)。

[本地适配器](local.py) run → reverse-compile → module.make → reverse-inspect → Trial.review → target.cleanup。编译产物由 [ReverseTarget](target.py) 持有。

[Trial](../../local_trial.py) 每轮新建。phase 发送 start，正常退出发 end，异常发 error 并重新抛出。observer 仅对 tracked 内的 tool_result 计数。review 的 end 表示核对结束，是否通过要看 message 或 Worker 的最终 status。

### 建议断点

| 源码位置 | 函数 | 暂停后检查 |
| --- | --- | --- |
| [local.py:32](local.py#L32) | `run` | 在 make 前记录阶段。若构造抛错，尚未进入持有 target 的 try/finally，应查构造方清理 |
| [local.py:35](local.py#L35) | `run` | 分别检查对象类型、binary.is_file()。compile/end 只表示 make 已返回 |
| [local.py:41](local.py#L41) | `run` | 检查测试替身是否接管 solve，当前事件节点应为 reverse-inspect |
| [local.py:46](local.py#L46) | `run` | 记录 target.workdir，单步返回调用方后检查目录已释放 |

### 离线复现

在 odele-ctf 根目录执行。需要单步时，将 `-m unittest` 替换为 `-m pdb -m unittest`，输入 `b agent/categories/reverse/local.py:32`，再输入 `c`。

```sh
ODELE_DB=:memory: .venv/bin/python -m unittest agent.test_local_trials.LocalTrials.test_failure_cleanup agent.test_local_trials.LocalTrials.test_worker_routes_and_isolation
```

[LocalTrials.sample](../../test_local_trials.py) 在临时目录创建空文件作为产物。正常测试验证 inspect → review；失败测试让 solve 抛出 stopped，检查 inspect/error 与目录回收。两项都不验证编译器、链接器或真实二进制执行。

### 控制台手动任务与平台任务

本地 run 生成 ReverseTarget 并清理编译目录。控制台样例说明走文本分支，没有 reverse-compile。 先看[控制台公共调用链](../../../docs/design.md#控制台公共调用链)，下列流程从 Worker 分派开始。

#### 手动提交

`doManual → POST /api/manual → manual_solve → Session.start → _run_session → build_task → prepare_attachments`

有团队、无具名样例和远程目标、全部附件均为文档时，[build_task](../../taskbuilder.py#L129) 通过 accepts_materials 提前返回空工具列表。没有附件也满足文档条件，此时不会命中 workflow.build。 团队非空时进入 run_team → Intake.handles → [materials](workflow.py#L21)。显式空团队会走 [solve](../../../backend/worker.py#L155)，不执行材料节点。

输入输出样例先交 examples 整理。是否比较取决于整理结果的前缀，不按附件数决定。

#### 平台任务

首页可直接选择 reverse 启动平台任务。 普通平台会话经过 prepare_platform → run_team → fetch_challenge → Intake.platform → platform_direction → [selected.materials](../../team.py#L1330) → Materials.finish。多份文档仍先进入 examples。平台返回非文档样本时，按兼容分支或方向冲突处理，不会调用本地 module.make。

模拟用例中，按 role/start 筛选应看到 `fetch → reverse-examples → reverse-compare → reverse-behavior`。这是[该组输入](../../test_platform_dispatch.py#L71)的预期顺序。手动材料分支没有 fetch。材料完成后直接返回，不执行通用计划。

若不满足材料条件且方向一致、输入检查通过，手动分支沿用 [build](workflow.py#L56) 的结果，平台分支才调用 [platform](workflow.py#L73)。兼容团队流程到达 [node_route](../../team.py#L1682) 时才会迭代 [stages](workflow.py#L41)。取回方向不同且无法走材料分支时会先停止。

#### 控制台断点与离线核对

| 位置 | 观察内容 |
| --- | --- |
| [team.py:1315](../../team.py#L1315) | 比较 category、direction、source.remote 和 source.documents_only，确认是否进入材料分支 |
| [workflow.py:25](workflow.py#L25) · materials | 记录第一个节点是否启动 |
| [workflow.py:27](workflow.py#L27) · materials | 只有整理结果以 MULTIPLE: 或 MULTIPLE：开头才追加 compare |
| [workflow.py:30](workflow.py#L30) · materials | 检查 behavior 前的 blocked 和 notes 数量。单样例可直接从 examples 到这里 |
| [materials.py:165](../../materials.py#L165) | 对照 blocked、notes 条数与输出报告。阶段结束后仍可能没有有效结果 |

在项目根目录运行[手动测试](../../test_materials.py)和[平台模拟测试](../../test_platform_dispatch.py)。后者覆盖六个方向，调试本篇时可在 materials 内用 `run.category == "reverse"` 过滤。

```sh
ODELE_DB=:memory: .venv/bin/python -m unittest \
  agent.test_materials.MaterialTests.test_documents_do_not_construct_target_tools \
  agent.test_platform_dispatch.PlatformDispatch.test_six_actual_categories
```

### 团队编排与上下文

[run_team](../../team.py#L1209) → team_for_category → [workflow.materials](workflow.py#L21) → [Materials.read](../../materials.py#L104) → run_loop → Materials.finish。材料流程按下面的条件顺序逐个调用角色，跳过团队长的通用计划。完整分支条件见上文。

#### 成员、卡片与工具

每行先按节点同名的成员 ID 匹配，再按 kind 回退。表中列出默认名单的回退结果。以事件中的 role_id 确认实际成员，不能只看节点名。分析节点对应 analyst=True。

| 节点与调用位置 | 节点职责 | 回退条件 → 默认成员 | 固定技能卡 | 允许工具 | 分析节点 |
| --- | --- | --- | --- | --- | --- |
| [reverse-examples](workflow.py#L25) | 样例整理员 | kind:recon → recon-reverse | [examples.md](material_skills/examples.md) | 无 | 否 |
| [reverse-compare](workflow.py#L28) | 样例比对员 | kind:recon → recon-reverse | [compare.md](material_skills/compare.md) | 无 | 否 |
| [reverse-behavior](workflow.py#L30) | 行为说明员 | kind:expert → expert-reverse | [behavior.md](material_skills/behavior.md) | 无 | 是 |

[固定卡加载](../../materials.py#L129)直接读取表中的文件。更改团队成员的 skills 列表不会替换这些卡。工具从本次任务提供的集合中按 allowed 选择，缺项或同名重复可在模型调用前触发 error。

#### 上下文与断点

examples 的返回值同时参与分支判断和记录。MULTIPLE 标记触发 compare，随后 behavior 会收到两份前序记录。单样例只带 examples。分支检查使用 read 的返回值，传给下个节点的记录则有长度上限。

在 [materials.py:118](../../materials.py#L118) 核对 member 的 id，在 [第 122 行](../../materials.py#L122) 核对 selected 的名称，在 [第 134 行](../../materials.py#L134) 核对 previous 长度。条件断点可设为 `self.category == "reverse"`。用多组公开输入输出样例，在 workflow.py 第 27 行查看是否命中标记。在 behavior 的 read 内核对 notes 顺序为样例整理、样例比对；所有节点均无工具。

#### 兼容团队分支

若调用栈经过 [node_route](../../team.py#L1682) → [workflow.stages](workflow.py#L41)，改查[团队编排公共断点](../../../docs/design.md#团队编排公共断点)中的依赖、技能索引与节点工具。兼容流程也会出现 reverse-compare。材料路径先看 MULTIPLE，兼容测试根据两类已有记录决定是否复核。可用调用栈区分同名阶段。

[离线阶段用例](../../test_category_stages.py)使用模拟角色返回值。材料分支的测试见上一节。

```sh
ODELE_DB=:memory: .venv/bin/python -m unittest agent.test_category_stages.CategoryStages.test_reverse_needs_both_sources_for_review
```
