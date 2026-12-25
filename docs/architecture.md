# 运行架构

[文档索引](README.md) · [调试指南与隔离回归](design.md)

## 先区分入口

| 入口 | 谁组装任务 | 谁执行 |
| --- | --- | --- |
| Web 命令行评测和具名本地 worker | [本地 Web 运行模块](../agent/categories/web/local.py) | run_fixture → 本地执行 → 代码校验 |
| Pwn 纯模拟评测和具名本地 worker | [本地 Pwn 运行模块](../agent/categories/pwn/local.py) | 模拟进程检查 → 评测 → 代码校验 |
| Reverse | [本地 Reverse](../agent/categories/reverse/local.py) | 编译 → 检查样例 → 校验，退出时清理编译目录 |
| Misc | [本地 Misc](../agent/categories/misc/local.py) | 准备 → 文本或受限交互 → 校验 |
| Forensics | [本地 Forensics](../agent/categories/forensics/local.py) | 创建材料 → 内嵌或工作目录分析 → 校验，退出时释放工作目录 |
| AI | [本地 AI](../agent/categories/ai/local.py) | 创建独立会话 → 对话 → 校验，退出时关闭 Defender |
| 控制台手动任务 | [controller](../backend/controller.py) 默认填入团队，worker 调用 build_task | team 非空走 run_team，否则走 solve |
| 平台任务 | [prepare_platform](../agent/taskbuilder.py) 创建工作目录和取题上下文 | [worker](../backend/worker.py) 取题后按返回分类和输入类型分派，Crypto 单独验证 |

worker 优先用[本地评测注册表](../agent/local_benchmarks.py)匹配具名、有 known_flag、非手动且无平台 token 的本地评测。上述六个方向已注册。Crypto 走独立验证入口。其余未匹配的手动任务按 team 条件分派。

本地执行直接把事件交给会话队列，不做平台实例失效判断。带附件时只调用[附件处理模块](../agent/attachments.py)。控制台任务构建器和团队编排模块在需要时才导入。

## 手动任务与平台任务

[任务分派器](../agent/taskbuilder.py) 根据注册表延迟加载一个方向的 `workflow.py`。每次创建独立工作目录和 ExitStack，负责复制附件、创建平台上下文、在构建失败或执行完毕时释放资源。返回值仍是原来的六元组。平台取题会原地更新本次任务的上下文。

| 需要调整的内容 | 修改位置 |
| --- | --- |
| 该方向的手动任务、具名兼容任务 | `agent/categories/<方向>/workflow.py` 的 `build(task)` |
| 平台工具和系统提示 | 同文件的 `platform(task)` |
| 侦察后或直接执行后的阶段顺序 | 同文件的 `stages(facts)` |
| 重复操作时的诊断提示 | 同文件的 `DIAGNOSTIC` |
| 内置样例、评测阶段、评测规则 | 已注册方向的 `local.py`、`local_skills/` |

### CTF2 拿题后的分派边界

[平台分派测试](../agent/test_platform_dispatch.py) 使用模拟回包检查当前控制台 Worker。六个方向都存在兼容分支。平台回包的已知分类优先于任务槽名，忽略大小写和两端空白。若从“其它”取得 AI 或 Forensics 文档，使用原始团队配置重新筛选该方向的角色。控制台保留原任务槽，通话记录中的 dispatch 消息标明实际方向及所走分支。

| 平台返回分类 | 方向内执行 | 同方向仍走公共规划器的条件 |
| --- | --- | --- |
| Web | 静态网页、文本附件 | 有远程目标或非文档附件 |
| Pwn | 进程状态和运行日志 | 有远程目标或非文档附件 |
| Reverse | 程序说明、输入输出样例 | 有远程目标或非文档附件 |
| Misc | 文本、排版、字典和文件整理 | 有远程目标 |
| Forensics | 内嵌材料、单文件和多来源取证 | 有远程目标 |
| AI | 文档、发言者和引文归属 | 有远程目标 |

上表的“远程目标”指取题后 targets 非空。若返回的已知分类与原槽不同且无法进入独立流程，结束本轮并说明原因，不把目标交给原槽的专家。缺少接题角色、平台题面获取失败或附件下载不完整时不进入公共规划器。一般平台取题仍可能按平台要求启动环境。这里只延迟创建兼容分支的客户端与工具，不改变平台容器协议。

每个方向的 workflow.py 在每一步通过 bindings 指定成员选择顺序，先找与阶段同名的成员 ID，如 ai-speakers，再按该步声明的角色类型选择方向成员和通用成员。卡片、允许使用的工具和切换条件均在方向内声明。platform_material_tools 只构造当前分支可用的工具；进入兼容分支才调用 platform(task)。旧 run_team_legacy 和直接调用 build_task 不属于此 Worker 路径。

### 从接题开始的材料分析

控制台配置了团队时，Worker 将输入类型交给方向模块。手动任务在创建模型请求前分派，平台任务在 fetch 成功后使用实际题面、目标和附件再次判断。无外部目标、非具名的材料任务可直接进入下表流程。每个方向的 `workflow.py` 中由 `materials(run)` 控制角色和阶段切换，公共团队长不生成初始 DAG，也不会在结束后重新规划。

| 方向 | 入口和阶段 | 可调用工具 |
| --- | --- | --- |
| Forensics | 题面材料直接交给题面取证员。有附件先登记，多附件再整理来源，最后交给证据分析员 | 仅分析阶段提供请求禁网的 Python |
| Misc | 单行文本直接分析，多行先记录排版。明确提及中文电码时切换到字典查阅。文件任务先登记格式再整理文件 | 字典分支仅用离线字典，文件整理仅用请求禁网的 Python |
| AI 文档 | 整理发言者，出现 AMBIGUOUS 标记时校对引文边界，再分析归属 | 无对话或目标工具 |
| Web 静态文档 | 有标记或附件时先整理可见页面结构，再回答原文内容问题 | 无 HTTP 客户端调用 |
| Reverse 程序说明 | 整理样例，出现 MULTIPLE 标记时比对多组样例，再说明已观察行为 | 不运行样本 |
| Pwn 运行日志 | 多行或附件先整理时间线，再解释运行状态 | 不启动进程或连接远端 |

[材料执行器](../agent/materials.py) 从当前方向的名册中优先选择有明确绑定的 recon 和 expert，其次使用同类通用成员。角色缺失、工具不全、材料下载失败、返回 MISSING 或超时会停止后续阶段。每次只注入当前步骤的 `material_skills/<卡名>.md`，不检索全局技能与历史教训。整理记录中的候选标记会在传给下游前隐去。分析阶段返回单一候选才会写入结果。过程记录直接组成复盘，不再另派报告员和记忆收割员。

Web、Reverse 和 Pwn 的文档入口接受粘贴文本及常用文本文件。小型 UTF-8 附件正文最多内联 8192 字节，平台预览仅读取本次工作目录内的普通文件。没有正文的文档请直接粘贴相关段落。手动解题页可选“仅分析粘贴的原文”，避免把正文中的链接或本地路径作为输入目标。模型请求仍使用配置的提供方。

### Crypto 独立验证流程

控制台的 Crypto 任务直接调用[方向入口](../agent/categories/crypto/workflow.py)的 `verify_session`。有无团队均不会进入公共规划器、单 Agent 解题循环、全局技能库或历史记忆。直接调用新版和旧版团队 API 也转到相同验证入口。既有命令行评测不在本次更改范围内。

平台接题员只读取题面和附件，不启动容器。输入登记员接收单个 JSON 对象，或一份 UTF-8 的 .json 或 .txt 附件，验证输入上限为 256 KiB。格式检查员拒绝重复、缺失和未知字段。参数检查员核对算法和摘要长度。编码检查员按指定编码读取消息。一致性验证员通过标准库检查给定消息和已知答案。这些角色由[本地函数](../agent/categories/crypto/verification.py)实现，不接受动态技能绑定。

支持 SHA-2 和 SHA-3 的 224、256、384 和 512 位摘要。`encoding` 可为 utf-8（默认）、hex 或标准 base64。以下示例可直接粘贴到手动解题页。

```json
{
  "algorithm": "SHA-256",
  "message": "abc",
  "encoding": "utf-8",
  "expected_hex": "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
}
```

输入无效时在对应阶段停止。控制台用 verification 单独保存 match、mismatch、invalid 或 error。验证不提取或提交 Flag。前三种结果保留待人工状态，执行异常标为错误。报告只记录阶段和核对结果，原始任务仍按控制台原有规则保存。

### 兼容团队流程

除 Crypto 外，未被材料入口接管的外部目标和具名兼容任务仍使用原团队调度。以下表格仅描述该路径。

团队长给出初始计划。存在可先执行的侦察节点时，执行器先运行这些节点，后续交给方向模块决定。直接执行的任务不会额外重复移交专家。每次移交后重新读取[本轮事实](../agent/stages.py)，同一阶段在一次任务中最多执行一次。决定条件只读取工具名称、返回次数、附件数和候选记录等元数据。

| 方向 | 分支和停止条件 |
| --- | --- |
| Web | 侦察后可并行安排探索者和专家。保留线索上报。分别统计 HTTP 和下载工具返回，缺少 HTTP 记录时明确注明。 |
| Pwn | 按是否提供交互通道区分。当前节点已经使用该通道时，保留这次交互，跳过重复移交。 |
| Reverse | 分开登记静态记录和运行记录。两者均存在且任务未结束时，进行一次只读一致性复核。 |
| Forensics | 区分外部附件和题面或内置材料。多份附件且有工作区工具返回时，复核材料出处。附件数量不包含内置材料。 |
| Misc | 区分文本、附件和交互返回。存在多个候选且尚未结束时，单独复核冲突。 |
| AI | 没有对话工具时仅处理材料，侦察后复核引文归属。有对话工具时只允许一个节点持有已使用的会话。 |
| 扩展方向 | 使用 generic 适配器，保留专家移交与本轮工具记录汇总。 |

只读复核调用一次无工具的模型，输入为脱敏后的题面和节点摘要，输出仅供复盘。工具返回次数包含错误返回，不能证明操作成功。流程消息会记录在控制台通话中。已有结果、审批拒绝、超时或执行异常时停止新增任务，仅保留记录和收尾。不会在图结束后再执行最初计划的剩余节点。对话和进程的单节点限制允许同一节点内多轮交互。

[团队执行器](../agent/team.py) 共享 LangGraph 调度、事件、依赖、审批、求助和收尾。Worker 调用 run_team。run_team_legacy 仍保留旧阶段逻辑。没有团队时使用 [solve](../agent/loop.py)，不经过团队阶段。

### 隔离规则

- [团队配置](../agent/team_config.py) 每次从已保存的名册复制当前方向可用的成员。空 directions 表示通用角色，多方向绑定在本次任务中只显示当前方向。初次规划、重规划和兜底都使用该名册。
- [技能解析](../agent/skills.py) 在 ID、标签及通配符选择时按 domain 过滤。空 domain 的卡片仍共享。phase 仍是元数据。配置页可以浏览完整目录。
- 团队使用的 [lessons 工具](../agent/memory.py) 固定读写当前方向，拒绝显式指定其他方向。[知识查询](../agent/tools/knowledge.py) 在限制结果条数前按方向筛选历史题解。旧记忆开关仍然生效。
- 隔离依据是方向配置和卡片元数据。共享卡、用户提供的上下文与附件内容不会自动按主题拆分。此处不改变系统权限或网络策略。

## 本地评测


本地 Web 从 [固定题单](../agent/categories/web/registry.py) 启动回环服务，每题独享临时目录和 HTTP 客户端。执行角色调用共享模型循环，核对角色用期望值比较结果，不调用模型。两个角色发出独立事件。默认上限 30 轮，worker 可传入 max_turns。具名本地入口接受附件，不接管带外部目标的任务。

本地提示词只加载 [评测规则](../agent/categories/web/local_skills/evaluation.md) 和 [记录说明](../agent/categories/web/local_skills/history.md)。工具限于单目标 HTTP、请求禁网的 Python 和本轮状态码查询。此处不读取团队配置、全局技能、历史题解或 lessons，不注入 spec.context，不生成额外模型报告。运行中的指导消息仍可用。状态记录仅保留最近 32 条，可按状态码检索。原先的多工具评测与这套配置无法直接比较成绩。

直接调用 build_task 仍兼容[Web 构建模块](../agent/categories/web/workflow.py)。要验证新执行路径，请从 worker_main 或 Web 评测入口运行。

### Pwn 模拟评测

Pwn 仅接管 SIMULATED 登记的 8 个 Python Process 模拟题。带外部目标、远程服务或附件的 worker 任务使用该方向的 workflow.py。命令行原题单仍含 real_ret2win，运行全部题目会进入原有真实二进制路径。下方离线测试不运行真实二进制。

Pwn 自行安排三个固定阶段，只有评测阶段调用模型。它只读取本目录的[评测规则](../agent/categories/pwn/local_skills/evaluation.md)和[记录说明](../agent/categories/pwn/local_skills/history.md)。本轮记忆按返回、错误、模拟崩溃分类计数，不保存原始输入输出，也不跨题检索。共享的 stage 仅发送开始、结束和错误事件。

### Reverse、Misc、Forensics 和 AI

四个方向分别维护题单、阶段、提示词、工具和可查询的记录类型。每个方向从自身 local_skills 目录按文件名加载规则。[通用评测工具](../agent/local_trial.py)提供阶段事件、规则文件读取、按工具统计和校验。记忆只包含本轮指定工具的调用次数。模型上下文和评测日志仍会包含工具原始输出。新入口不会检索全局技能、历史题解或个人配置库。

四个方向的专属 worker 入口只接受题单中的内置样例。带外部目标或附件的任务使用对应方向的 workflow.py。Misc 的 pyjail 在当前进程执行输入，专属入口只在命令行评测中处理它，worker 使用该方向的 workflow.py。AI 的 --runs 每次都新建 Defender 和统计记录。真实 AI 评测仍会调用模型服务。

### 离线验证

在仓库根目录运行以下命令。测试需要允许绑定回环端口，无需模型密钥。

```sh
.venv/bin/python -W error::ResourceWarning -m unittest agent.test_platform_dispatch agent.categories.crypto.test_verification agent.test_materials agent.test_category_stages agent.test_workflow_isolation agent.test_local_trials agent.categories.pwn.test_local agent.categories.web.test_local agent.categories.web.test_workflow agent.test_team_config
.venv/bin/python agent/categories/web/test_offline.py
.venv/bin/python agent/test_team_offline.py
.venv/bin/python agent/test_skill_search.py
```

第一组测试覆盖跨方向角色、技能、旧记忆、资源清理及阶段隔离，还会启动新的 Python 进程，对比命令行评测和带附件的 worker 收到的系统提示与工具名称，并检查导入的模块。第二组用脚本化模型验证本地 HTTP 回环。最后两组覆盖原有团队与技能检索逻辑。

Reverse 的单元测试使用临时样例替身。真实编译与回环检查另运行 `.venv/bin/python agent/categories/reverse/test_offline.py`，需要可用的 clang、系统 SDK、链接器和 objdump。平台与手动任务仍使用共享的节点指令和角色默认值。

本地评测和外部任务的网络权限不同。控制台自定义任务缺少 known_flag 时会允许 Python 联网。不要将工作目录或子进程视作完整的宿主机隔离。

## Worker 公共接口和生命周期

- [任务构建](../agent/taskbuilder.py)返回的 `Built` 可以按字段访问，也保留原来的六项解包顺序。调用方负责执行 `cleanup()`。延迟组装时，`prepare_platform()` 返回的 `Task` 持有资源栈，后续仍可登记清理函数。调用 `Task.close()` 会逆序释放资源，最后删除工作目录。
- [配置](../agent/config.py)在 Worker 入口保存当前模型和服务配置的快照。方向密钥只在当前作用域生效。向线程池提交任务时用 `bind_provider()` 传递快照，任务结束后恢复线程原有配置。任务输入和平台历史列表按会话复制。SQLite 会话规格只用 `use_direction_key` 标记方向密钥绑定。每次启动、重试或继续时，`Session.start()` 根据当前方向配置解析密钥，未绑定时沿用主密钥。手动会话没有此标记时仍沿用默认配置。
- [事件通道](../backend/worker_events.py)保留原有字典协议。`put()` 直接发送消息，`observe()` 另外保存独立的报告历史。两者在同一把锁下发送。Worker 清理结束后调用 `finish()`，只发送一次 `__done__`，忽略之后的事件。
- [模型调用](../agent/loop.py)按调用关闭一次性客户端。通过 `chat_fn()` 创建多轮会话时，使用 `with managed_chat(chat_fn(model)) as chat` 管理生命周期。`run_loop()` 不接管外部传入的回调。
- 每次应用关闭时，后台线程结束当前轮次后退出。模块级数据库连接跨应用生命周期复用，进程退出时关闭。单独创建的 `Settings` 和 `Manager` 由创建方调用 `close()`。

### 平台凭据和旧会话

字段对照、重试顺序和清理限制见[会话凭据、重试与环境清理](design/session-credentials.md)。

打开控制台数据库时，[迁移逻辑](../backend/db.py)检查 `sessions.spec` 中的顶层字段。它将 `llm_api_key` 替换为方向绑定标记，把 `ctf2_token` 和 `tokens` 分别替换为 `ctf2_token_ref` 和有序的 `token_refs`。引用使用带固定前缀的 SHA-256 摘要。迁移可重复执行，只更新匹配的规格，不改动配置池、历史备份或无法解析的 JSON。

[凭据解析](../backend/session_tokens.py)按引用匹配设置或环境变量中的 Token。重排令牌池不会改变原账号。启动时只恢复仍在配置中的原备用列表。原主 Token 缺失时，重试和继续返回 HTTP 409 并保留历史。重新添加原 Token 后可以重试。若环境由备用账号创建，新会话会随环境 ID 记录实际账号引用。清理旧环境时，缺少此记录的历史会话沿用原主账号。找不到对应凭据时跳过该环境，避免误用同一索引上的其他账号。

在仓库根目录运行离线接口回归。测试使用模拟客户端、内存队列和临时数据库。

```sh
.venv/bin/python -W error::ResourceWarning -m unittest backend.test_worker_runtime backend.test_session_keys
```
