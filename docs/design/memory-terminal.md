# A3-1 运行终态与启动幂等

适用于单后端宿主的 P1 无工具 memory-task 路径，含单节点和团队。调用方须在旧宿主退出后再启动接管进程。没有启用生产路由或新增真实模型调用。

## 启动请求

[Controller.run_memory_task](../../backend/controller.py#L503) 接受可选 request_id。宿主应在第一次请求前保存业务请求 ID，传输超时或重启后重发原 ID 与原参数。省略时每次调用视为新的业务请求。新建、继续、从头重试各使用自己的 ID。继续和重试还需原来的会话 ID 与预期父检查点。

[Launch](../../backend/memory/lifecycle.py#L82) 以项目和请求 ID 的摘要定位操作回执，校验目标、动作、预期检查点、步骤清单和复核集合。步骤修订摘要包含模型、权限、输入和字段。传输工厂和账单读取函数由受信宿主提供。启动回执只存摘要和运行 ID。

- 新建会话、运行、首个检查点和启动回执同事务提交。已有占位会话保留原身份。提交前失败可以重新提交，提交后丢失响应可按回执找回运行。
- 同一请求在执行中重发，返回当前会话，可从状态检查是否完成。完成或中断后重发不启动 Worker。需要继续时另发 resume。重启后不从数据库还原模型回复正文。
- 原 ID 改参、会话已进入更新的运行、删除后的迟到重放均拒绝。明确发起 retry 会独立执行并生成本次运行的候选，重复投递同一个 retry 不再执行。不同运行的候选数不能作为独立证据数。

## 收尾与恢复

[Runs.close](../../backend/memory/repositories/runs.py#L77) 在同一 SQLite 事务内更新运行、候选、当前会话状态和完成标记。正常关闭同时记录本次运行已确认的模型返回数，关闭操作回执与该事务一起提交。只有当前运行能更新关联会话。

[Manager](../../backend/manager.py#L369) 在收尾异常时核对项目、会话和运行。已完成则沿用结果，仍在运行的孤立任务按中断处理。启动时同时核对历史已取消和未正常退出的会话。已确认批次在收尾提交前中断时，恢复只重新核验投影并收尾。未确认步骤仍需显式复核。启动幂等不能推断外部请求是否已扣费。

## 离线验证

[专项测试](../../backend/memory/test_task_receipts.py)以模拟传输、真实子进程和临时迁移库检查数据库与逐调用模拟账单。以下故障均在批次已确认后注入。

| 故障 | 重启后会话和运行 | 待审候选 | 单节点 / 双节点累计调用 |
|---|---|---:|---:|
| 收尾事务提交前强制退出 | 均为 interrupted | 0 | 1 / 2 |
| 对上述任务显式继续 | 均为 completed | 1 | 1 / 2 |
| 收尾事务提交后立即强制退出 | 均为 completed | 1 | 1 / 2 |

另测候选插入回滚、历史状态纠正、并发重复启动、启动事务回滚、提交后超时、重复继续与重试、删除后重放。第三次审计的 lost_ack 原检查重新执行后，重启时会话和运行均为 completed，待审候选 1 条。[审计时原始观察](p1-audit-3/results.json)保留不变。

```sh
export ODELE_DB=:memory: ODELE_MEMORY_MODE=auto HF_HUB_OFFLINE=1 DEEPSEEK_API_KEY='' CTF_API_KEY=''
.venv/bin/python -m unittest backend.memory.test_task_receipts -v
PYTHONPATH=.:docs/design/p1-audit-3 .venv/bin/python -c 'import probe; print(probe.lost_ack())'
```
