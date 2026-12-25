# P1.5 偏好审核 Worker 与会话清理

[普通会话共同链路与 F3 离线复测](memory-session-tasks.md)覆盖受信无工具单节点和团队任务。真实供应商账单及全量生产入口仍待验收。以下保留原阶段记录。

本轮接入范围为受信宿主发起的无工具偏好审核。使用实际 Manager、spawn 子进程、worker_main、MemoryServer、MemoryClient 和隔离 SQLite，模型传输由测试替身提供。未启用线上流量，未接入自动解题、攻击工具、密码分析或通用团队调度。主任务入口的记忆接入不在本轮验证范围内。

## 宿主调用

[Manager](../../backend/manager.py) 在 P1 模式提供 new_preference_review(title, folder=None) 和同步方法 review_preferences(session, keys, transport, **options)。仅宿主代码可传入可由 spawn 加载的受信 transport。没有通过会话 JSON、控制台参数或普通 retry 接口加载模型传输或身份授权的入口。

一个偏好键对应一个节点。单节点和多节点使用[同一个 Worker 入口](../../backend/worker.py)和[同一套审核实现](../../backend/memory/review_worker.py)。每个任务只传入本批节点授权、预期版本和独立通道。线程共享受信调度器，节点并非不同操作系统安全主体。宿主负责确认调用方对指定项目和偏好键拥有审核权限。

1. 宿主先写入 begin 检查点，再签发本批授权。签发后变更检查点会使整批上下文失效。
2. 每个节点只能读取一个偏好，核对版本并组装提示。transport.prepare(key) 只准备发送资源，不接收正文。准备完成后立即 validate_context，只有 send 才允许一次 send(prompt)。模型适配器负责将明确的通过结果解析为 True，禁止在适配器中隐式重试。已发出的内容无法因后续撤销而追回。
3. 宿主在全部节点成功且 Worker 正常退出后[整批确认](memory-batch.md)，任一失败则整批不发布。验证记录、有效来源和检查点版本均须匹配。确认和对来源版本的依赖在同一事务提交。修正来源会使旧确认失效。运行日志中不保存提示正文和模型原始回复。
4. 停止、超时或 Worker 丢失将运行置为 interrupted。仅已提交确认可用于恢复。action="resume" 要求节点集合和顺序一致，reset 明确列出经宿主核对可重做的全部不确定步骤。action="retry" 创建全新尝试，保留父运行引用，不继承旧确认。若主进程中断后仍有 running 记录，宿主核实原进程已消失后才可指定 confirmed_orphan 为该会话最新运行的准确 ID。不会自动重放外部调用。

## 会话生命周期

单会话、批量和文件夹删除共用[事务清理](../../backend/memory/session_cleanup.py)。运行中、跨项目、恢复模式或仍被外部证据引用时拒绝清理。删除关闭运行的原文、检查点、事件、读取记录、反馈和节点尝试，清除关联候选内容，保留不含正文的操作标记以阻止迟到重放。项目级独立偏好保留。先提交数据库事务，再移除内存中的会话。该操作不擦除独立备份。

## 离线验证

```sh
export ODELE_DB=:memory: ODELE_MEMORY_MODE=auto
.venv/bin/python -m unittest backend.memory.test_review_worker -v
.venv/bin/python -m unittest discover -s backend/memory -t . -q
.venv/bin/python -m unittest backend.test_reviews backend.test_worker_runtime -q
```

[端到端测试](../../backend/memory/test_review_worker.py)用不同偏好值检查节点隔离，在组装与发送之间撤销偏好，确认模拟模型没有收到请求。测试还覆盖强制退出、人工停止、重开 Manager、宿主未落终态、部分成功后的续跑、重试隔离、版本修正、删除回滚与文件夹隔离。测试仅使用临时数据，未采集真实模型质量或费用。
