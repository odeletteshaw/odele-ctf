# Misc · 独立验证设计与现行流程

[题型索引](../../../docs/design.md) · [Worker 事件](../../../docs/design/worker.md)

## 独立验证重构方案

**设计目标，尚未实施。** Misc 自行决定输入准入、角色与节点、技能卡、工具范围、上下文、证据要求和最终判定。共享层只提供运行服务。接口与状态含义见[公共契约](../../../docs/design/category-verification.md)。

### 现有实现与差距

[本地入口](local.py#L28) 按模块分模式，[控制台](workflow.py#L21) 按附件、行数和词语分支，节点结果目前由共享 Materials 解释。

### 目标调用链

`MiscInput → select_format → normalize_view → check_expected → MiscResult`

题型自管文字、排版、字典和表格路径。保存原文与展示视图的对应关系。附件清单优先，缺失时停止；字典与表格使用不同的私有工具许可。普通文本不继承两者的工具。

**判定规则。** 先确定比较方式和版本。默认逐字符核对，只有题面明确允许时才折叠空白、转换数值或忽略顺序。表格按指定列、单位和重复项核对。没有确定预期时只输出可复核记录。

### 文件与迁移顺序

1. 在本目录新增 `pipeline.py`，实现 prepare 和 verify，分别接收不可变请求与受限运行接口。现有 [workflow.py](workflow.py) 保留为迁移期适配入口。CLI、手动、平台输入分别做来源转换，同一规则版本共用本题型判定。
2. 新增 `policy.py` 管理本题型的步骤、依赖、节点可见字段及能力范围。先迁出 format → table 路径，再迁出 layout → dictionary 或 text。将格式判断从模型回复中分离，既有交互样例单独登记支持范围，不把未知输入自动转为交互任务。
3. 新增 `verdict.py`，仅消费已核对的本次证据和可选平台回执，返回带原因及证据引用的 VerificationResult。对照旧路径离线复算后按来源切换。新路径异常时显式返回错误，禁止自动重跑旧流程。

### 与独立记忆系统的边界

建议用 `source → format_view → answer_check` 作为可恢复的粗粒度步骤。它们属于检查点清单，条件角色仍由本题型内部调度。新增 `memory_policy.py` 只声明字段白名单、失效条件及允许用途，宿主负责签发和收回授权。详见[独立记忆系统](../../../docs/design/category-verification.md#独立记忆系统)。

保存格式版本、列映射引用和比较模式。分隔符、编码、字典版本或单位变化时废弃对应视图及下游结果。长期记忆不得带入旧答案或上一次的归一化规则。

### 检查点失效示例

同一目标下，宿主按下表登记产物引用。下表假设旧运行的三步均已确认，且能精确定位变更范围。

| 步骤 | 产物引用指向 | 变更与复核范围 |
| --- | --- | --- |
| `source` | 原始材料版本 | 输入整体替换，三步均复核 |
| `format_view` | 格式视图 | 分隔符、排版或字典版本变化，复核本步及后续步骤 |
| `answer_check` | 结果对照记录 | 仅调整允许误差且规范化结果未变，复核末步 |

[检查点接入与离线验收](../../../docs/design/category-verification.md#检查点接入与离线验收)使用这组三步名称验证恢复、重试和中断。宿主仍须核实引用可读且来源有效；该测试不验证题型业务结论。

### 新增验收条件

拟新增 `test_verification_contract.py`。前导零、空行、重复列、混合单位和不完整附件分别验证。相同原文切换比较模式后不能沿用旧检查点。

同时验证未接入记忆时可以独立完成新任务，已撤销的来源不能用于恢复，验证函数不读取其他题型状态。下方现有测试不能替代这些待实现的验收用例。

---

## 现行实现与调试

以下函数、断点与测试对应当前代码。迁移完成前，排查线上或本地行为以本节为准。

### 入口与调用链

[命令行](evaluate.py) → [evaluate_local](../../local_trial.py) → benchmark → attempt → run。[Worker](../../../backend/worker.py) → [local_runner](../../local_benchmarks.py) → [accepts → run_spec → run](local.py)。手动任务、平台任务、带附件或外部目标的输入不走此专用入口，另见 [workflow.py](workflow.py)。

[本地适配器](local.py) run → 判断模块身份 → misc-prepare → misc-text 或 misc-interactive → misc-review。分支由模块对象决定，题面内容不会切换模式。

[Trial](../../local_trial.py) 每轮新建。phase 发送 start，正常退出发 end，异常发 error 并重新抛出。observer 仅对 tracked 内的 tool_result 计数。review 的 end 表示核对结束，是否通过要看 message 或 Worker 的最终 status。

### 建议断点

| 源码位置 | 函数 | 暂停后检查 |
| --- | --- | --- |
| [local.py:19](local.py#L19) | `accepts` | 即便名称在 CHALLENGES，pyjail 也被专用 Worker 入口排除 |
| [local.py:34](local.py#L34) | `run` | 检查 interactive 和 target 类型。文本模式使用生成的题面，交互模式使用模块描述 |
| [local.py:41](local.py#L41) | `run` | 检查 mode 与 local_skills 下的同名规则文件是否一致，读取失败仍属于 prepare 阶段 |
| [local.py:43](local.py#L43) | `run` | 核对 user 的来源和 trial.tracked，避免打印原文 |
| [local.py:45](local.py#L45) | `run` | 查看是否进入复核。无结果的正常返回仍会触发复核 |

### 离线复现

在 odele-ctf 根目录执行。需要单步时，将 `-m unittest` 替换为 `-m pdb -m unittest`，输入 `b agent/categories/misc/local.py:19`，再输入 `c`。

```sh
ODELE_DB=:memory: .venv/bin/python -m unittest agent.test_local_trials.LocalTrials.test_text_interactive_and_inline_variants agent.test_local_trials.LocalTrials.test_worker_routes_and_isolation
```

[分支测试](../../test_local_trials.py) 直接调用 run 并替换 solve，只检查两种模式的装配，不执行交互输入。用 morse 验证 Worker 路由。若直接调用命中交互分支而 Worker 没有命中，先对照 accepts，二者入口不同。

### 控制台手动任务与平台任务

本地按模块身份区分 text 与 interactive。控制台按附件和文本内容决定节点，不使用本地 misc-prepare。 先看[控制台公共调用链](../../../docs/design.md#控制台公共调用链)，下列流程从 Worker 分派开始。

#### 手动提交

`doManual → POST /api/manual → manual_solve → Session.start → _run_session → build_task → prepare_attachments`

[build_task](../../taskbuilder.py#L131) 先执行 [workflow.build](workflow.py#L58)。该方向没有 accepts_materials 预判，团队分派发生在构建之后。 团队非空时进入 run_team → Intake.handles → [materials](workflow.py#L21)。显式空团队会走 [solve](../../../backend/worker.py#L155)，不执行材料节点。

有附件优先走 format → table。纯文本去除首尾空白后多行才有 layout；包含“电码”或忽略大小写匹配 telegraph 时走 dictionary，其余走 text。

#### 平台任务

首页可直接选择 misc 启动平台任务。 普通平台会话经过 prepare_platform → run_team → fetch_challenge → Intake.platform → platform_direction → [selected.materials](../../team.py#L1330) → Materials.finish。平台按实际附件数选择材料所需的工具。没有文档扩展名限制。下载失败先由 run_team 截停，不应落入纯文本分支。

模拟用例中，按 role/start 筛选应看到 `fetch → misc-layout → misc-dictionary`。这是[该组输入](../../test_platform_dispatch.py#L71)的预期顺序。手动材料分支没有 fetch。材料完成后直接返回，不执行通用计划。

若不满足材料条件且方向一致、输入检查通过，手动分支沿用 [build](workflow.py#L58) 的结果，平台分支才调用 [platform](workflow.py#L64)。兼容团队流程到达 [node_route](../../team.py#L1682) 时才会迭代 [stages](workflow.py#L45)。取回方向不同且无法走材料分支时会先停止。

#### 控制台断点与离线核对

| 位置 | 观察内容 |
| --- | --- |
| [team.py:1315](../../team.py#L1315) | 比较 category、direction、source.remote 和 source.documents_only，确认是否进入材料分支 |
| [workflow.py:25](workflow.py#L25) · materials | 检查附件数量。附件分支优先于描述关键词 |
| [workflow.py:32](workflow.py#L32) · materials | 检查 lines 数量，单行不会触发 layout |
| [workflow.py:35](workflow.py#L35) · materials | 核对是否应出现 dictionary，普通文本应出现 misc-text |
| [materials.py:165](../../materials.py#L165) | 对照 blocked、notes 条数与输出报告。阶段结束后仍可能没有有效结果 |

在项目根目录运行[手动测试](../../test_materials.py)和[平台模拟测试](../../test_platform_dispatch.py)。后者覆盖六个方向，调试本篇时可在 materials 内用 `run.category == "misc"` 过滤。

```sh
ODELE_DB=:memory: .venv/bin/python -m unittest \
  agent.test_materials.MaterialTests.test_misc_uses_only_required_skills \
  agent.test_platform_dispatch.PlatformDispatch.test_six_actual_categories
```

### 团队编排与上下文

[run_team](../../team.py#L1209) → team_for_category → [workflow.materials](workflow.py#L21) → [Materials.read](../../materials.py#L104) → run_loop → Materials.finish。材料流程按下面的条件顺序逐个调用角色，跳过团队长的通用计划。完整分支条件见上文。

#### 成员、卡片与工具

每行先按节点同名的成员 ID 匹配，再按 kind 回退。表中列出默认名单的回退结果。以事件中的 role_id 确认实际成员，不能只看节点名。分析节点对应 analyst=True。

| 节点与调用位置 | 节点职责 | 回退条件 → 默认成员 | 固定技能卡 | 允许工具 | 分析节点 |
| --- | --- | --- | --- | --- | --- |
| [misc-format](workflow.py#L26) | 格式登记员 | kind:recon → recon-misc | [format.md](material_skills/format.md) | 无 | 否 |
| [misc-table](workflow.py#L28) | 文件整理员 | kind:expert → expert-misc | [table.md](material_skills/table.md) | run_python | 是 |
| [misc-layout](workflow.py#L33) | 排版记录员 | kind:recon → recon-misc | [layout.md](material_skills/layout.md) | 无 | 否 |
| [misc-dictionary](workflow.py#L36) | 字典查阅员 | kind:expert → expert-misc | [dictionary.md](material_skills/dictionary.md) | ctc_decode | 是 |
| [misc-text](workflow.py#L39) | 文本分析员 | kind:expert → expert-misc | [text.md](material_skills/text.md) | 无 | 是 |

[固定卡加载](../../materials.py#L129)直接读取表中的文件。更改团队成员的 skills 列表不会替换这些卡。工具从本次任务提供的集合中按 allowed 选择，缺项或同名重复可在模型调用前触发 error。

#### 上下文与断点

附件分支把 format 记录的表头、分隔符与列含义传给 table。多行文本由 layout 记录空行和前导零，再交给 dictionary 或 text。两个分支不共享前一轮的排版记录。

在 [materials.py:118](../../materials.py#L118) 核对 member 的 id，在 [第 122 行](../../materials.py#L122) 核对 selected 的名称，在 [第 134 行](../../materials.py#L134) 核对 previous 长度。条件断点可设为 `self.category == "misc"`。比较三次独立请求。单行普通文本的工具列表为空，多行电码只有末节点绑定字典，附件整理只有 table 绑定工作区工具。若 format 报 MISSING，检查 table 是否正确跳过。

#### 兼容团队分支

若调用栈经过 [node_route](../../team.py#L1682) → [workflow.stages](workflow.py#L45)，改查[团队编排公共断点](../../../docs/design.md#团队编排公共断点)中的依赖、技能索引与节点工具。兼容测试里的 misc-conflict 触发复核，不增加一轮计划。仅看到 misc-text 时还需查看是否经过 Materials.read。

[离线阶段用例](../../test_category_stages.py)使用模拟角色返回值。材料分支的测试见上一节。

```sh
ODELE_DB=:memory: .venv/bin/python -m unittest agent.test_category_stages.CategoryStages.test_misc_conflict_does_not_replan
```
