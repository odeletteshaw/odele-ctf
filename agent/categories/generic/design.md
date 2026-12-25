# Generic · 独立验证设计与现行流程

[题型索引](../../../docs/design.md) · [Worker 事件](../../../docs/design/worker.md)

## 独立验证重构方案

**设计目标，尚未实施。** Generic 自行决定输入准入、角色与节点、技能卡、工具范围、上下文、证据要求和最终判定。共享层只提供运行服务。接口与状态含义见[公共契约](../../../docs/design/category-verification.md)。

### 现有实现与差距

[workflow_for](../../taskbuilder.py#L89) 将扩展方向指向 Generic，[generic.build](workflow.py#L16) 负责组装，判定仍交给通用团队。others 与有明确分类的扩展方向共用模块，没有独立本地题单。

### 目标调用链

`GenericInput → resolve_contract → validate_fields → compare_expected → GenericResult`

Generic 只处理显式登记的通用资料校验，例如按给定字段清单检查结构化记录。每份契约列出字段、类型、允许缺失值和可比较的预期。others 是请求标签，已识别的具体题型在宿主确认后直接交给所属包。

**判定规则。** 没有登记契约时返回 inconclusive 和 unsupported_contract，不自动调用通用团队。结构无效为 invalid；给定预期与可比较值不符为 failed。只有明确声明为格式检查的任务可以仅凭结构通过。

### 文件与迁移顺序

1. 在本目录新增 `pipeline.py`，实现 prepare 和 verify，分别接收不可变请求与受限运行接口。现有 [workflow.py](workflow.py) 保留为迁移期适配入口。CLI、手动、平台输入分别做来源转换，同一规则版本共用本题型判定。
2. 新增 `policy.py` 管理本题型的步骤、依赖、节点可见字段及能力范围。建立 Generic 自有契约表和最小离线样例。对现有 cloud、blockchain、ics、iot、ir、pentest 逐项登记支持状态，未迁移任务标记旧版或不支持。若某方向需要专门业务规则，为其新建独立包，不在 Generic 内追加跨题型分派。
3. 新增 `verdict.py`，仅消费已核对的本次证据和可选平台回执，返回带原因及证据引用的 VerificationResult。对照旧路径离线复算后按来源切换。新路径异常时显式返回错误，禁止自动重跑旧流程。

### 与独立记忆系统的边界

建议用 `contract_ref → fields → comparison` 作为可恢复的粗粒度步骤。它们属于检查点清单，条件角色仍由本题型内部调度。新增 `memory_policy.py` 只声明字段白名单、失效条件及允许用途，宿主负责签发和收回授权。详见[独立记忆系统](../../../docs/design/category-verification.md#独立记忆系统)。

记忆范围包含实际扩展方向和契约版本，不能仅用 generic 或 others 分区。方向未确定时禁止召回和写入。仅保存规则版本和缺失字段编号；方向重判后释放旧授权并新建尝试。

### 检查点失效示例

同一目标下，宿主按下表登记产物引用。下表假设旧运行的三步均已确认，且能精确定位变更范围。

| 步骤 | 产物引用指向 | 变更与复核范围 |
| --- | --- | --- |
| `contract_ref` | 已登记契约引用 | 输入整体替换，三步均复核 |
| `fields` | 字段检查记录 | 字段类型或必填规则变化，复核本步及后续步骤 |
| `comparison` | 预期对照记录 | 仅修改同一契约的比较策略，复核末步 |

[检查点接入与离线验收](../../../docs/design/category-verification.md#检查点接入与离线验收)使用这组三步名称验证恢复、重试和中断。宿主仍须核实引用可读且来源有效；该测试不验证题型业务结论。

### 新增验收条件

拟新增 `test_verification_contract.py`。已登记格式、未知分类、缺字段、无预期逐项测试。模拟 others 返回 AI 时只调用 AI 一次；不同扩展方向即使字段同名也不可共享记忆。

同时验证未接入记忆时可以独立完成新任务，已撤销的来源不能用于恢复，验证函数不读取其他题型状态。下方现有测试不能替代这些待实现的验收用例。

---

## 现行实现与调试

以下函数、断点与测试对应当前代码。迁移完成前，排查线上或本地行为以本节为准。

### 入口与调用链

[build_task → workflow_for → _allocate](../../taskbuilder.py) → [generic.build](workflow.py) → Built → 调用方 cleanup。当前 EXTRA_DIRECTIONS 包含 cloud、blockchain、ics、iot、ir、pentest、others。复用构建模块时仍保留原始分类。没有独立 local.py 或 CLI 题单。

### 建议断点

| 源码位置 | 函数 | 暂停后检查 |
| --- | --- | --- |
| [../../taskbuilder.py:115](../../taskbuilder.py#L115) | `build_task` | 非平台未知分类在此被拒绝。缺省分类为 web，不能用缺省值测试 generic |
| [../../taskbuilder.py:91](../../taskbuilder.py#L91) | `workflow_for` | 检查 category 与 module，cloud 应映射到 generic 模块 |
| [workflow.py:17](workflow.py#L17) | `build` | 纯文本测试中 task.targets 为空，应进入文本分支 |
| [workflow.py:22](workflow.py#L22) | `build` | 检查传入的 direction 仍为 cloud。若另一路径创建客户端，关闭回调由 task.resources 持有 |
| [../../taskbuilder.py:133](../../taskbuilder.py#L133) | `build_task` | 核对 cleanup 已移交，调用方负责释放临时目录 |

### 离线复现

在 odele-ctf 根目录执行。需要单步时，将 `-m unittest` 替换为 `-m pdb -m unittest`，输入 `b agent/taskbuilder.py:115`，再输入 `c`。

```sh
ODELE_DB=:memory: .venv/bin/python -m unittest agent.test_workflow_isolation.TaskIsolation.test_generic_knowledge_uses_requested_category
```

[分类隔离用例](../../test_workflow_isolation.py) 替换查询依赖，用 cloud 构建文本任务，检查历史查询收到原分类。若断点未命中，先区分 platform 与 build。另一个独立入口 stages 是生成器，只有被迭代时才执行；最终 generic-summary 记录 facts.results 长度。该用例只验证文本分支。

### 控制台手动任务与平台任务

Generic 没有独立本地评测。首页将“其它”编码为 others，不能从菜单直接选择所有 EXTRA_DIRECTIONS。参见[控制台公共调用链](../../../docs/design.md#控制台公共调用链)。

#### 手动提交

doManual → POST /api/manual → manual_solve → Session.start → build_task → workflow_for("others") → generic.build。首页 MATERIALS 没有 others，纯文字且未识别路径或 URL 时会在提交前返回。上文的 cloud 文本单测直接调用构建器，没有经过这道表单检查。

有团队时 run_team → Intake.handles 返回假，因为 generic 没有 materials 函数。进入兼容团队流程后，node_route 可以迭代 generic.stages。显式空团队则直接走 Worker 的 solve。

#### 平台任务

doStart → _step_slot → prepare_platform → run_team → fetch_challenge → platform_direction。分派要同时看请求分类和取回分类。

| 条件 | 走向与断点 |
| --- | --- |
| 取回 AI 或 Forensics 文档且符合材料条件 | [team.py:1320](../../team.py#L1320) 按实际方向重选成员，随后进入 [AI](../ai/design.md) 或 [Forensics](../forensics/design.md) 的 materials，不会命中 generic.platform |
| 已识别的实际方向不同且不满足材料条件 | [team.py:1339](../../team.py#L1339) 返回输入问题，避免继续使用原团队 |
| 返回标签不在六个材料分类内 | [materials.py:48](../../materials.py#L48) 保留请求方向。若无下载错误并通过检查，[team.py:1356](../../team.py#L1356) 调用 [generic.platform](workflow.py#L27)，不调用手动构建器 |
| 兼容团队进入路由 | [workflow.py:11](workflow.py#L11) 检查 facts.recon，随后在第 13 行生成 generic-summary |

在项目根目录执行[模拟分派测试](../../test_platform_dispatch.py)。第一项包含 others 转入两种材料流程，第二项验证方向不匹配时停止。它们没有运行真实平台或通用规划器。

```sh
ODELE_DB=:memory: .venv/bin/python -m unittest \
  agent.test_platform_dispatch.PlatformDispatch.test_six_actual_categories \
  agent.test_platform_dispatch.PlatformDispatch.test_mismatched_environment_does_not_use_wrong_team
```

### 团队编排与上下文

先在 [team.py:1311](../../team.py#L1311) 比较请求与实际分类。若改派给 AI 或 Forensics 的材料节点，直接查对应方向的固定卡表。保留 Generic 且进入团队计划时，按以下调用链检查。

#### 成员与技能

1. [team_for_category](../../team_config.py#L179) 保留通用成员及方向匹配者。默认名单没有 recon-others 或 expert-others。cloud 等扩展方向虽然复用 generic 模块，筛选时仍使用原分类。
2. [run_team](../../team.py#L1367) 用 resolve → briefing 构建团队长摘要。团队长收到成员列表、方向、任务说明及平台信息。_parse_plan → [_clean_nodes](../../team.py#L214) 过滤未知成员、保留给系统调度的角色和无效依赖。若结果为空，检查 _fallback_nodes。
3. [_run_node](../../team.py#L448) 对选中的成员单独调用 resolve → index → role_skill_tool，再用 playbook 载入正文。检查 entries 的数量与类别。空列表不会创建角色技能查询工具。成员工具集合由 kind 决定，详细断点见[团队编排公共断点](../../../docs/design.md#团队编排公共断点)。

#### 流转与上下文

[状态图](../../team.py#L1734)从 execute 到 route。route 可结束、请求用户输入或转 lead_plan。lead_plan 完成后重新进入 execute。generic.stages 在路由时提供阶段记录，generic-summary 中的数量来自 facts.results，不是成员数。

| 断点 | 调试问题 |
| --- | --- |
| [team.py:1395](../../team.py#L1395) | 原始计划中的 role 是否存在于当前 workers？对照清理后的 nodes |
| [team.py:1497](../../team.py#L1497) | 普通节点声明的依赖是否已有 outputs？同一批次的无依赖节点不会自动共享全部文本 |
| [team.py:1513](../../team.py#L1513) | 哪些来源组成 context_text？报告角色还接收 stage_notes |
| [team.py:1544](../../team.py#L1544) | 节点返回后，确认 outputs、json_pool、traces 使用同一节点 ID |
| [workflow.py:13](workflow.py#L13) | 检查结果计数与界面阶段摘要是否一致 |

用离线替身分别检查扩展分类传递、共享团队过滤与技能域过滤。后两项使用 Misc 作为测试分类，验证公共逻辑。

```sh
ODELE_DB=:memory: .venv/bin/python -m unittest \
  agent.test_workflow_isolation.TaskIsolation.test_generic_knowledge_uses_requested_category \
  agent.test_workflow_isolation.TaskIsolation.test_roster_and_replanning \
  agent.test_workflow_isolation.TaskIsolation.test_skill_selectors_respect_domain
```
