# Forensics · 独立验证设计与现行流程

[题型索引](../../../docs/design.md) · [Worker 事件](../../../docs/design/worker.md)

## 独立验证重构方案

**设计目标，尚未实施。** Forensics 自行决定输入准入、角色与节点、技能卡、工具范围、上下文、证据要求和最终判定。共享层只提供运行服务。接口与状态含义见[公共契约](../../../docs/design/category-verification.md)。

### 现有实现与差距

[本地入口](local.py#L34) 依据 Workspace 类型分流，[控制台](workflow.py#L17) 按附件数选择节点。共享 notes 传递文字，文件数量本身无法证明来源独立。

### 目标调用链

`EvidenceInput → inventory → group_sources → check_citations → EvidenceResult`

题型接收只读材料清单或内嵌文本，给每份材料分配版本和来源标识。inventory 输出清单，sources 建立原件与副本的关系，evidence 按引用核对。内嵌输入由 inline 直接生成行号引用。

**判定规则。** 逐条验证所引文件版本、位置与片段是否一致。需要多来源时按独立来源组计算，副本不重复计数。材料不齐或无法确认独立性时返回 inconclusive，引用无效与结论错误分别报告。

### 文件与迁移顺序

1. 在本目录新增 `pipeline.py`，实现 prepare 和 verify，分别接收不可变请求与受限运行接口。现有 [workflow.py](workflow.py) 保留为迁移期适配入口。CLI、手动、平台输入分别做来源转换，同一规则版本共用本题型判定。
2. 新增 `policy.py` 管理本题型的步骤、依赖、节点可见字段及能力范围。将 Workspace 生命周期留给资源适配器，将来源划分和检查规则迁入本包。以结构化引用取代下游拼接全部笔记；只读核验不修改原件。
3. 新增 `verdict.py`，仅消费已核对的本次证据和可选平台回执，返回带原因及证据引用的 VerificationResult。对照旧路径离线复算后按来源切换。新路径异常时显式返回错误，禁止自动重跑旧流程。

### 与独立记忆系统的边界

建议用 `manifest → source_groups → citations` 作为可恢复的粗粒度步骤。它们属于检查点清单，条件角色仍由本题型内部调度。新增 `memory_policy.py` 只声明字段白名单、失效条件及允许用途，宿主负责签发和收回授权。详见[独立记忆系统](../../../docs/design/category-verification.md#独立记忆系统)。

仅存受控产物 ID、来源组与定位信息。不得把原件、个人数据或绝对路径写入长期记忆。文件撤销后使依赖它的引用和结论失效；其余来源须重新检查是否满足数量要求。

### 检查点失效示例

同一目标下，宿主按下表登记产物引用。下表假设旧运行的三步均已确认，且能精确定位变更范围。

| 步骤 | 产物引用指向 | 变更与复核范围 |
| --- | --- | --- |
| `manifest` | 材料清单版本 | 输入整体替换，三步均复核 |
| `source_groups` | 独立来源分组 | 副本识别规则变化，复核本步及后续步骤 |
| `citations` | 证据定位记录 | 只改变引用行号核对规则，复核末步 |

[检查点接入与离线验收](../../../docs/design/category-verification.md#检查点接入与离线验收)使用这组三步名称验证恢复、重试和中断。宿主仍须核实引用可读且来源有效；该测试不验证题型业务结论。

### 新增验收条件

拟新增 `test_verification_contract.py`。两份副本只计一个来源；位置越界不通过；替换文件后旧引用失效；缺失材料与正常空文件有不同原因码。

同时验证未接入记忆时可以独立完成新任务，已撤销的来源不能用于恢复，验证函数不读取其他题型状态。下方现有测试不能替代这些待实现的验收用例。

---

## 现行实现与调试

以下函数、断点与测试对应当前代码。迁移完成前，排查线上或本地行为以本节为准。

### 入口与调用链

[命令行](evaluate.py) → [evaluate_local](../../local_trial.py) → benchmark → attempt → run。[Worker](../../../backend/worker.py) → [local_runner](../../local_benchmarks.py) → [accepts → run_spec → run](local.py)。手动任务、平台任务、带附件或外部目标的输入不走此专用入口，另见 [workflow.py](workflow.py)。

[本地适配器](local.py) run → forensics-prepare → module.make → 按 [Workspace](workspace.py) 类型选 forensics-workspace 或 forensics-inline → forensics-review → 条件清理。

[Trial](../../local_trial.py) 每轮新建。phase 发送 start，正常退出发 end，异常发 error 并重新抛出。observer 仅对 tracked 内的 tool_result 计数。review 的 end 表示核对结束，是否通过要看 message 或 Worker 的最终 status。

### 建议断点

| 源码位置 | 函数 | 暂停后检查 |
| --- | --- | --- |
| [local.py:38](local.py#L38) | `run` | 查看 type(target).__name__，材料大小或扩展名不直接决定此处分支 |
| [local.py:42](local.py#L42) | `run` | 工作目录模式传 workspace.dir，内嵌模式传 None。目录须在调用间保持有效 |
| [local.py:44](local.py#L44) | `run` | 目录模式使用模块描述，内嵌模式直接使用 target。只检查类型与长度 |
| [local.py:50](local.py#L50) | `run` | 工作目录模式在 finally 清理，内嵌模式不会命中 |

### 离线复现

在 odele-ctf 根目录执行。需要单步时，将 `-m unittest` 替换为 `-m pdb -m unittest`，输入 `b agent/categories/forensics/local.py:38`，再输入 `c`。

```sh
ODELE_DB=:memory: .venv/bin/python -m unittest agent.test_local_trials.LocalTrials.test_worker_routes_and_isolation agent.test_local_trials.LocalTrials.test_text_interactive_and_inline_variants agent.test_local_trials.LocalTrials.test_failure_cleanup
```

[LocalTrials](../../test_local_trials.py) 用 large_blob 检查 workspace 节点，用 magic_bytes 走内嵌分支。异常用例在 solve 处中断，回到调用方后验证 workspace.dir.exists() 为假。若 prepare 就出错，先查 make 是否已返回对象。

### 控制台手动任务与平台任务

本地 run 根据 Workspace 类型选 inline 或 workspace。控制台依据 Intake 的附件数分派，inline 节点同名也不能据此判断入口。 先看[控制台公共调用链](../../../docs/design.md#控制台公共调用链)，下列流程从 Worker 分派开始。

#### 手动提交

`doManual → POST /api/manual → manual_solve → Session.start → _run_session → build_task → prepare_attachments`

[build_task](../../taskbuilder.py#L131) 先执行 [workflow.build](workflow.py#L49)。该方向没有 accepts_materials 预判，团队分派发生在构建之后。 团队非空时进入 run_team → Intake.handles → [materials](workflow.py#L17)。显式空团队会走 [solve](../../../backend/worker.py#L155)，不执行材料节点。

附件为零且描述非空时走 inline；一份材料走 inventory → evidence；多份材料在两者之间增加 sources。没有材料也没有文字时发 forensics-stop。

#### 平台任务

首页的 forensics 只开放手动标签。平台测试从 others 槽位取回 forensics 标签，不能在首页直接选择此方向启动自动任务。 普通平台会话经过 prepare_platform → run_team → fetch_challenge → Intake.platform → platform_direction → [selected.materials](../../team.py#L1330) → Materials.finish。平台按成功下载的文件数判断是否需要来源整理，任何下载失败都会先终止。材料分支使用本次平台工作目录，预览条数不等于附件数。

模拟用例中，按 role/start 筛选应看到 `fetch → forensics-inventory → forensics-sources → forensics-evidence`。这是[该组输入](../../test_platform_dispatch.py#L71)的预期顺序。手动材料分支没有 fetch。材料完成后直接返回，不执行通用计划。

若不满足材料条件且方向一致、输入检查通过，手动分支沿用 [build](workflow.py#L49) 的结果，平台分支才调用 [platform](workflow.py#L67)。兼容团队流程到达 [node_route](../../team.py#L1682) 时才会迭代 [stages](workflow.py#L36)。取回方向不同且无法走材料分支时会先停止。

#### 控制台断点与离线核对

| 位置 | 观察内容 |
| --- | --- |
| [team.py:1315](../../team.py#L1315) | 比较 category、direction、source.remote 和 source.documents_only，确认是否进入材料分支 |
| [workflow.py:21](workflow.py#L21) · materials | 确认 source.attachments，不用描述中提到的文件数替代 |
| [workflow.py:24](workflow.py#L24) · materials | 多于一份才进入 sources |
| [workflow.py:29](workflow.py#L29) · materials | 检查是否走内嵌题面，不能把缺失附件当作已成功下载 |
| [materials.py:165](../../materials.py#L165) | 对照 blocked、notes 条数与输出报告。阶段结束后仍可能没有有效结果 |

在项目根目录运行[手动测试](../../test_materials.py)和[平台模拟测试](../../test_platform_dispatch.py)。后者覆盖六个方向，调试本篇时可在 materials 内用 `run.category == "forensics"` 过滤。

```sh
ODELE_DB=:memory: .venv/bin/python -m unittest \
  agent.test_materials.MaterialTests.test_forensics_material_count_and_tool_gates \
  agent.test_platform_dispatch.PlatformDispatch.test_six_actual_categories
```

### 团队编排与上下文

[run_team](../../team.py#L1209) → team_for_category → [workflow.materials](workflow.py#L17) → [Materials.read](../../materials.py#L104) → run_loop → Materials.finish。材料流程按下面的条件顺序逐个调用角色，跳过团队长的通用计划。完整分支条件见上文。

#### 成员、卡片与工具

每行先按节点同名的成员 ID 匹配，再按 kind 回退。表中列出默认名单的回退结果。以事件中的 role_id 确认实际成员，不能只看节点名。分析节点对应 analyst=True。

| 节点与调用位置 | 节点职责 | 回退条件 → 默认成员 | 固定技能卡 | 允许工具 | 分析节点 |
| --- | --- | --- | --- | --- | --- |
| [forensics-inventory](workflow.py#L22) | 材料登记员 | kind:recon → recon-forensics | [inventory.md](material_skills/inventory.md) | 无 | 否 |
| [forensics-sources](workflow.py#L25) | 来源整理员 | kind:recon → recon-forensics | [sources.md](material_skills/sources.md) | 无 | 否 |
| [forensics-evidence](workflow.py#L27) | 证据分析员 | kind:expert → expert-forensics | [evidence.md](material_skills/evidence.md) | run_python | 是 |
| [forensics-inline](workflow.py#L30) | 题面取证员 | kind:expert → expert-forensics | [inline.md](material_skills/inline.md) | run_python | 是 |

[固定卡加载](../../materials.py#L129)直接读取表中的文件。更改团队成员的 skills 列表不会替换这些卡。工具从本次任务提供的集合中按 allowed 选择，缺项或同名重复可在模型调用前触发 error。

#### 上下文与断点

inventory 记录文件清单。多份附件再由 sources 区分独立来源和副本。evidence 同时收到原始题面与前序清单；inline 则从题面直接开始。传递的是文字记录，文件由当前任务工作区持有。

在 [materials.py:118](../../materials.py#L118) 核对 member 的 id，在 [第 122 行](../../materials.py#L122) 核对 selected 的名称，在 [第 134 行](../../materials.py#L134) 核对 previous 长度。条件断点可设为 `self.category == "forensics"`。用双附件测试，进入 evidence 时应有两份 notes。前两个节点的 selected 为空，最后一个节点才收到工作区工具。检查 user 是否含两份记录，system 应只加载当前卡。

#### 兼容团队分支

若调用栈经过 [node_route](../../team.py#L1682) → [workflow.stages](workflow.py#L36)，改查[团队编排公共断点](../../../docs/design.md#团队编排公共断点)中的依赖、技能索引与节点工具。兼容测试中 forensics-sources 表示多来源复核；材料路径的同名节点位于 evidence 之前。核对调用方与角色事件。

[离线阶段用例](../../test_category_stages.py)使用模拟角色返回值。材料分支的测试见上一节。

```sh
ODELE_DB=:memory: .venv/bin/python -m unittest agent.test_category_stages.CategoryStages.test_forensics_multi_source
```
