# Worker 事件与资源生命周期

[调试总览](../design.md) · [进程入口](../../backend/worker.py) · [事件通道](../../backend/worker_events.py) · [主进程消费](../../backend/manager.py)

## 断点没有命中时先查入口

Session.start 在子进程执行 worker_main。调试器只附加主进程时，可在 Session.drain 查看接收结果。要检查生产端，可直接运行[离线 Worker 测试](../../backend/test_worker_runtime.py)，用内存队列观察顺序。

| 分支 | 进入条件和退出位置 | 调试注意 |
| --- | --- | --- |
| 偏好审核 | preference_review 非空，直接转 [review_worker](../../backend/memory/review_worker.py) | 同时携带非空 spec 会抛 ValueError，普通通道尚未创建 |
| 本地样例 | _run_session 中 local_runner 返回运行器 | 通过 put 发送事件后提前返回，不经过通用 build_task |
| 专门校验 | workflow 提供 verify_session | 先写报告，再发送带 verification 的 status，查看详情的 verification_summary |
| 延迟构建 | prepare_platform 返回 Task | resources 登记 Task.close，可继续登记后续资源 |
| 常规构建 | build_task 返回 Built | 调用方接管 cleanup，构建中途异常由内部 ExitStack 回滚 |

## 一条事件如何到达页面

普通 Worker 在 provider_scope 内复制规格并移除临时模型密钥。WorkerChannel.put 发送深拷贝；observe 还把独立副本存入 history。finish 与两种发送共用锁，只发送一次 `__done__`，之后忽略新事件。

主进程 Session.drain 忽略非字典。结束标记只置 done，不进 transcript。其余字典先交给 _apply，即使更新抛异常也会追加到 transcript。因此调试时按“发送的 type → 收到的键名 → state 变化 → 详情字段”逐项核对。

| 事件 | _apply 的结果 | 常见误判 |
| --- | --- | --- |
| agent / tool_call | 更新回复数或调用次数、按名称计数，路径去重 | 路径数不会随每次调用增长 |
| status / writeup | 更新状态或替换报告文本，非空 error 会保留 | 后来的状态没有 error 字段时，旧错误仍可见 |
| role / message | 分别保留最近 60 和 200 条 | 有摘要的角色另存 review_summaries，复盘可比时间线更长 |
| mention / approval | 各保留 40 条，结束事件逆序匹配同 node 最新 pending | 观察对应事件是否返回，HTTP 确认不会直接清除 pending |

## 退出时如何定位资源问题

[任务构建](../../agent/taskbuilder.py)在 .task-runs 下用 TemporaryDirectory 创建工作目录。成功时 pop_all 转移资源所有权，关闭时按登记逆序释放。模型客户端由[调用层](../../agent/loop.py)管理，managed_chat 在退出时关闭工厂创建的会话，run_loop 不接管注入的回调。

普通 _run_session 抛异常时，worker_main 发送 error 状态，在 finally 中关闭资源，最后 finish。resources.close 的异常被抑制，收到结束标记仍需独立检查清理结果。进程被强制终止时不能假设 finally 已执行。

| 想验证的边界 | backend.test_worker_runtime 用例 |
| --- | --- |
| 初始化中途失败 | test_partial_build_rolls_back |
| 延迟追加的资源 | test_task_snapshot_and_late_resources |
| 清理失败和结束顺序 | test_cleanup_failure_precedes_done_and_preserves_status |
| 事件副本和结束后写入 | test_snapshot_and_terminal_event |
| 客户端正常与异常退出 | test_clients_close_on_return_and_raise |
