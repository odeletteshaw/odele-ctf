# Web · 独立验证设计与现行流程

[题型索引](../../../docs/design.md) · [Worker 事件](../../../docs/design/worker.md)

## 独立验证重构方案

**设计目标，尚未实施。** Web 自行决定输入准入、角色与节点、技能卡、工具范围、上下文、证据要求和最终判定。共享层只提供运行服务。接口与状态含义见[公共契约](../../../docs/design/category-verification.md)。

### 现有实现与差距

[local.run_fixture](local.py#L35) 管回环样例，[workflow.materials](workflow.py#L21) 管静态内容。是否走文档分支由共享构建器预判，状态码窗口与最终判分分属不同层。

### 目标调用链

`WebInput → classify_source → index_document → verify_references → WebResult`

把本地回环样例、静态摘录及平台材料分别标明来源。文档入口只读提供的内容，网页中出现链接不改变来源。由 Web 决定是否先做 document 整理，content 只接收页面版本、可见文本和段落引用。

**判定规则。** 本地沿用隔离样例的期望值比较；文档核对引用位置和对应原文，可核对的结构化预期全部一致才通过。没有权威预期时报告可追溯性并返回 inconclusive。HTTP 200、角色 end 和模型文本都不足以确认答案。

### 文件与迁移顺序

1. 在本目录新增 `pipeline.py`，实现 prepare 和 verify，分别接收不可变请求与受限运行接口。现有 [workflow.py](workflow.py) 保留为迁移期适配入口。CLI、手动、平台输入分别做来源转换，同一规则版本共用本题型判定。
2. 新增 `policy.py` 管理本题型的步骤、依赖、节点可见字段及能力范围。先将 RunMemory 限定为当次诊断计数，再从 workflow.materials 迁出 document 与 content 的选择及工具为空的约束。把地址与材料混合的输入纳入显式分类测试。
3. 新增 `verdict.py`，仅消费已核对的本次证据和可选平台回执，返回带原因及证据引用的 VerificationResult。对照旧路径离线复算后按来源切换。新路径异常时显式返回错误，禁止自动重跑旧流程。

### 与独立记忆系统的边界

建议用 `source → visible_text → references` 作为可恢复的粗粒度步骤。它们属于检查点清单，条件角色仍由本题型内部调度。新增 `memory_policy.py` 只声明字段白名单、失效条件及允许用途，宿主负责签发和收回授权。详见[独立记忆系统](../../../docs/design/category-verification.md#独立记忆系统)。

页面版本或解析规则变化时重建文本索引并废弃旧引用。只保留受控材料引用和段落编号，响应正文、请求头、Cookie 与完整地址不写长期记忆。

### 检查点失效示例

同一目标下，宿主按下表登记产物引用。下表假设旧运行的三步均已确认，且能精确定位变更范围。

| 步骤 | 产物引用指向 | 变更与复核范围 |
| --- | --- | --- |
| `source` | 页面材料版本 | 输入整体替换，三步均复核 |
| `visible_text` | 可见文本索引 | 页面解析器升级，复核本步及后续步骤 |
| `references` | 引文核对记录 | 只改变引用位置的判定范围，复核末步 |

[检查点接入与离线验收](../../../docs/design/category-verification.md#检查点接入与离线验收)使用这组三步名称验证恢复、重试和中断。宿主仍须核实引用可读且来源有效；该测试不验证题型业务结论。

### 新增验收条件

拟新增 `test_verification_contract.py`。同一页面同一预期在本地文档样例与手动入口结论一致；变更一段后旧位置不可复用；仅有响应状态时不得通过。

同时验证未接入记忆时可以独立完成新任务，已撤销的来源不能用于恢复，验证函数不读取其他题型状态。下方现有测试不能替代这些待实现的验收用例。

---

## 现行实现与调试

以下函数、断点与测试对应当前代码。迁移完成前，排查线上或本地行为以本节为准。

### 入口与调用链

[命令行](evaluate.py) benchmark → _make → _solve → run_fixture。清理由 benchmark 的 cleanup 回调负责。

[Worker](../../../backend/worker.py) → local_runner → [accepts → run_spec](local.py) → [start_fixture](fixtures.py) → run_fixture → prepare → _run → web-local → web-review。run_spec 在 finally 调用 close_fixture。这里允许内置样例携带附件；显式目标、URL 或远程服务会被 accepts 排除。

### 建议断点

| 源码位置 | 函数 | 暂停后检查 |
| --- | --- | --- |
| [local.py:27](local.py#L27) | `run_spec` | 在服务创建前核对样例名是否存在于 [注册表](registry.py)。若此处抛 PermissionError，先查回环监听权限 |
| [local.py:37](local.py#L37) | `run_fixture` | url 必须精确对应 127.0.0.1 和 server.server_port，失败发生在创建临时目录之前 |
| [local.py:42](local.py#L42) | `run_fixture` | 只看附件块是否为空、工作目录是否存在。进入 _run 前已创建客户端 |
| [local.py:55](local.py#L55) | `RunMemory.observe` | 只统计 HTTP 工具结果中以 HTTP 和数字状态码开头的输出，最多保留最近 32 条 |
| [fixtures.py:12](fixtures.py#L12) | `close_fixture` | shutdown 之后即使出现异常也尝试 server_close |

### 离线复现

在 odele-ctf 根目录执行。需要单步时，将 `-m unittest` 替换为 `-m pdb -m unittest`，输入 `b agent/categories/web/local.py:27`，再输入 `c`。

```sh
ODELE_DB=:memory: .venv/bin/python -m unittest agent.categories.web.test_local
```

[test_worker_isolation](test_local.py) 用替身连续运行两次，首次读取历史均为 (empty)。若事件只有 running、error、__done__，在 start_fixture 检查是否已取得服务对象。test_reject_nonlocal_fixture 单独验证地址拒绝分支。完整测试需允许绑定本机回环端口。

### 控制台手动任务与平台任务

本地 run_fixture 启动的回环服务和 RunMemory 状态码窗口都不参与静态文档流程。 先看[控制台公共调用链](../../../docs/design.md#控制台公共调用链)，下列流程从 Worker 分派开始。

#### 手动提交

`doManual → POST /api/manual → manual_solve → Session.start → _run_session → build_task → prepare_attachments`

有团队、无具名样例和远程目标、全部附件均为文档时，[build_task](../../taskbuilder.py#L129) 通过 accepts_materials 提前返回空工具列表。没有附件也满足文档条件，此时不会命中 workflow.build。 团队非空时进入 run_team → Intake.handles → [materials](workflow.py#L21)。显式空团队会走 [solve](../../../backend/worker.py#L155)，不执行材料节点。

手动粘贴 HTML 时可用原文模式保留内容。带文档附件或描述中出现 `<` 才先整理页面，否则直接读正文。

#### 平台任务

首页可直接选择 web 启动平台任务。 普通平台会话经过 prepare_platform → run_team → fetch_challenge → Intake.platform → platform_direction → [selected.materials](../../team.py#L1330) → Materials.finish。平台按附件后缀判断能否进入文档分支。附件存在即可触发整理节点，即使 document_preview 因大小或编码跳过正文。

模拟用例中，按 role/start 筛选应看到 `fetch → web-document → web-content`。这是[该组输入](../../test_platform_dispatch.py#L71)的预期顺序。手动材料分支没有 fetch。材料完成后直接返回，不执行通用计划。

若不满足材料条件且方向一致、输入检查通过，手动分支沿用 [build](workflow.py#L49) 的结果，平台分支才调用 [platform](workflow.py#L67)。兼容团队流程到达 [node_route](../../team.py#L1682) 时才会迭代 [stages](workflow.py#L37)。取回方向不同且无法走材料分支时会先停止。

#### 控制台断点与离线核对

| 位置 | 观察内容 |
| --- | --- |
| [team.py:1315](../../team.py#L1315) | 比较 category、direction、source.remote 和 source.documents_only，确认是否进入材料分支 |
| [workflow.py:22](workflow.py#L22) · materials | 先检查描述去空白后是否非空，空输入且无附件会发 web-stop |
| [workflow.py:25](workflow.py#L25) · materials | 比较 attachments 和描述中的小于号。没有 document 节点可能是正常分支 |
| [workflow.py:28](workflow.py#L28) · materials | 确认进入正文阶段，若上一阶段已阻断，read 会直接返回 |
| [materials.py:165](../../materials.py#L165) | 对照 blocked、notes 条数与输出报告。阶段结束后仍可能没有有效结果 |

在项目根目录运行[手动测试](../../test_materials.py)和[平台模拟测试](../../test_platform_dispatch.py)。后者覆盖六个方向，调试本篇时可在 materials 内用 `run.category == "web"` 过滤。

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
| [web-document](workflow.py#L26) | 页面整理员 | kind:recon → recon-web | [document.md](material_skills/document.md) | 无 | 否 |
| [web-content](workflow.py#L28) | 内容分析员 | kind:expert → expert-web | [content.md](material_skills/content.md) | 无 | 是 |

[固定卡加载](../../materials.py#L129)直接读取表中的文件。更改团队成员的 skills 列表不会替换这些卡。工具从本次任务提供的集合中按 allowed 选择，缺项或同名重复可在模型调用前触发 error。

#### 上下文与断点

页面整理员把可见标题、正文和表格位置写入 notes。内容分析员收到原始页面摘录和这些记录。普通单段描述可直达 content，此时 previous 为空。

在 [materials.py:118](../../materials.py#L118) 核对 member 的 id，在 [第 122 行](../../materials.py#L122) 核对 selected 的名称，在 [第 134 行](../../materials.py#L134) 核对 previous 长度。条件断点可设为 `self.category == "web"`。用 HTML 摘录观察 web-document → web-content。两次 selected 都应为空，第二次 user 才有前序记录。若只有正文节点，核对原文是否含小于号。

#### 兼容团队分支

若调用栈经过 [node_route](../../team.py#L1682) → [workflow.stages](workflow.py#L37)，改查[团队编排公共断点](../../../docs/design.md#团队编排公共断点)中的依赖、技能索引与节点工具。兼容测试中的 web-responses 和 web-downloads 是阶段记录，不对应 document.md 或 content.md。

[离线阶段用例](../../test_category_stages.py)使用模拟角色返回值。材料分支的测试见上一节。

```sh
ODELE_DB=:memory: .venv/bin/python -m unittest agent.test_category_stages.CategoryStages.test_web_records_and_parallel_role
```
