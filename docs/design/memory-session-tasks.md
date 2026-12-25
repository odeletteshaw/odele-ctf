# 普通会话共同链路与 F3 离线复测

[AF-2 报告任务控制台](memory-report-console.md)已通过无工具模拟验收。[AF-3 受控报告入口](memory-report-gate.md)已完成模拟闭环，短输入成本超限触发停用。[AF-4 恢复与发布互锁](memory-recovery-interlock.md)已完成本机模拟验收。正式效果与生产部署仍待验证。以下保留原阶段记录。

[多批次运行与 12 份报告验收](memory-multibatch.md)已通过受信无工具单 Agent 和多 Agent 离线复测。下文保留历史阶段结论。正式采样与灰度仍未开启。

[A3-3 独立计量账本](memory-billing.md)已完成离线复测。会话清理保留无正文计量记录，真实供应商对账与生产准入仍待验收。

[A3-2 输入来源管理](memory-inputs.md)已通过无工具单节点和团队离线复测。Job 改用带来源的输入片段，宿主须在用户输入时建立来源。

[A3-1 运行终态与启动幂等](memory-terminal.md)已完成受信无工具任务离线复测。历史审计结论保留。

本次将第二次审计中的共同业务入口要求和 F3 计量要求一起验证。入口为受信宿主调用的无工具报告任务。生产路由、原有工具调度、对外 HTTP 任务启动和真实模型配置均未启用或变更。

## 宿主调用

[Controller.run_memory_task](../../backend/controller.py) 同步接收 [Plan](../../backend/memory/session_tasks.py)，返回普通 Session。每个计划包含一个或多个按依赖顺序排列的 Job、预期模型、按运行创建传输的工厂和按运行读取账单的函数。每批最多 8 个节点，按已确认依赖分批执行。调用者负责输入来源、项目和节点授权。传输提供 count 与 send_metered 或 send，须能在 spawn 子进程加载。before_send 可在每次发送前拒绝授权。宿主必须独立执行实际费用限制，Token 窗口不能替代费用授权。

- 新建调用 run_memory_task(plan, title=...)。也可以通过 Manager.start_pending_session 绑定已创建的占位会话。会话规格只存 memory-task 标记，禁止从会话 JSON 解析适配器或授权。
- 继续调用 run_memory_task(plan, session_id=..., action="resume", expected=(上次运行 ID, 检查点版本), reset=已核准重做的步骤键)。宿主重取原始输入和授权。节点、模型、字段、提示和权限摘要必须一致。已确认且仍有效的步骤不再发送。输入变化使用 retry，避免沿用旧结果。
- 返回的 Session.task_answers 仅包含本次新完成的回答，仅在内存中交付。重启后恢复检查点、来源和可核验的候选投影，无法恢复模型原始回复。不得将这些回复拼入新提示，历史派生输入通过 Manager.task_output 与 transform 继承确认引用。
- 模型只建议字段值。宿主提供可授权复核的结构化报告并指定字段。发送前检查报告格式与禁存内容，发布时精确比对字段，运行成功收尾才形成待审候选。未声明来源字段的任务仅返回结果。人工批准后仍受条件、有效期及来源约束。

## 发布与计量

普通会话沿用 [Manager](../../backend/manager.py) 的归档和检查点切换。真实 worker_main 子进程经 MemoryClient 并行准备每个节点的上下文，按授权顺序发送，逐次复核发送前与返回后的有效性。失败时保留调用事实，节点确认和产物遵循 [F4](memory-batch.md) 整批提交。已提交后收尾中断时，恢复只复核有效投影并收尾。

账单函数按运行返回全部 (回执 SHA-256 摘要, 输入 Token, 输出 Token，可选纳美元金额) 记录。每个新执行节点须有一次有效返回。宿主在事务外取得账单，[发布事务](../../backend/memory/batch.py)逐行比较该运行的全部调用，顺序无关。缺少 ID 或 usage、重复、缺项、多项、数值不符均阻止发布。成功时在确认事件中保存规范化账单摘要。待确认请求不会因新运行成功而消失。

[反馈页](../../frontend/src/pages/MemoryFeedback.jsx)区分本地回执用量和具有整批账单核对记录的调用。项目存在未核实调用时 statement_tokens 为 null。历史兼容入口仍保留缺少 usage 的回执。任务、请求和已发送版本分别评价，禁止把任务评价自动计入每条版本。恢复运行的原调用仍归属原运行。

## 入口清单

[当前静态扫描](../../scripts/memory_readiness.py)识别 5 处 session_task 调用点，分别为 Controller 新建和继续或重试、Manager 新建和占位启动、Plan 调用 Worker。另有 4 处 lifecycle_only 调用点，仅接入会话生命周期。原 8 处 excluded、1 处偏好审核 Worker 和 1 处无工具 Worker 仍分别登记。数量表示代码位置，不能据此推导流量覆盖率。新增入口会改变覆盖摘要，旧版冻结清单和签名不能用于当前版本放行。

## 离线验收

[专项测试](../../backend/memory/test_session_tasks.py)使用临时迁移库、模拟模型和模拟传输独立写出的账单文件。模型使用字节估算，账单与模拟供应商同源，无法证明外部供应商计费完整性。

| 场景 | 验收证据 |
| --- | --- |
| 普通单节点及团队 | 节点按权限注入，零注入仍留回执。同一批次确认，人工审批后另一会话召回。通过反馈 API 按三种范围评价 |
| 失效 | 组装后撤销阻止发送，已撤销的跨会话来源和跨项目权限被拒绝 |
| F3 | 缺用量、缺回执 ID、额外账单和 Token 偏差均无确认或候选，未知总量不显示为零 |
| F4 | 第一次调用关联后抛异常，两个调用均无结果绑定，无确认或候选 |
| 重启 | 第二个节点退出后两步均待核对。整批复核后新运行成功，原未确认费用保留。提交后收尾异常不重发，候选仅生成一次。完成后会话状态漏写可修复 |
| 入口隔离 | 缺少受信计划不能回落到普通工具 Worker，重试创建独立运行 |

复现命令在 odele-ctf 目录运行。

```sh
export ODELE_DB=:memory: ODELE_MEMORY_MODE=auto HF_HUB_OFFLINE=1 DEEPSEEK_API_KEY='' CTF_API_KEY=''
.venv/bin/python -m unittest backend.memory.test_session_tasks -v
.venv/bin/python -m unittest discover -s backend/memory -t . -q
.venv/bin/python -m unittest backend.test_reviews backend.test_worker_runtime backend.test_session_keys -q
```

正式 F3 仍需真实供应商独立账单、采样登记、测量包和费用账本逐笔核对。生产入口覆盖、独立盲测、任务质量和 15% 成本门槛、审批及灰度条件仍须单独验收。
