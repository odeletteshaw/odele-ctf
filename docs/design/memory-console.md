# 记忆管理的读写与冲突排查

[调试总览](../design.md) · [页面](../../frontend/src/pages/MemoryPage.jsx) · [HTTP 契约](../../backend/memory/api.py) · [事务](../../backend/memory/transaction.py) · [P1 设计](memory-p1.md)

## 先查当前读的是哪套数据

打开 /memory，观察 `GET /api/memory/status` 的 mode 和 project。路由在创建时捕获 Manager 的模式与项目。数据库切换后若返回要求重启的冲突，页面刷新不会重建服务端路由。

| mode | 页面行为 | 先查哪里 |
| --- | --- | --- |
| legacy | 展示 LegacyMemoryPage | 查 /api/memory/lessons。Manager._remember 仅在 legacy 下为 solved 且有标题或报告的会话写旧记忆池 |
| p1 | 获取条目和候选队列 | 核对项目、筛选、分页、候选审核结果。不能从会话完成直接推断条目已发布 |
| recovery | 管理页面可用，页面提示召回和自动提炼暂停 | 分开验证管理操作和运行时读取 |
| off | 显示关闭提示 | 核对[模式判定](../../backend/memory/switch.py)，依赖 P1 服务的接口会返回 503 |

p1 和 recovery 下，页面并行读取 items 与 candidates，两者都成功才更新列表。items 支持 kind、state、source、q、limit、offset。若翻页后为空，页面会回到第一页。status 中的 jobs 是待清理任务，unassigned 是尚无目标引用的隔离旧记录 ID。

## 以候选审核为例

1. 从 candidates 取候选 ID 和 lock_version。页面向 `POST /api/memory/candidates/{cid}/decisions` 发送 decision 和 expected，后者取候选当前版本。decision 可为 approve、correct、reject。不要把目标条目的 version 当成候选的 expected。
2. [memoryApi](../../frontend/src/api.js) 为本次写入生成 operation_id。后端 Operation.write 增加 console 前缀，创建独立请求 ID 和 5 秒截止时间。请求 ID 标记一次尝试，操作 ID 标记同一次业务写入。
3. [LongTerm](../../backend/memory/longterm.py) 调用 Store.write。一次事务内检查作用域、预留回执、执行变更并完成回执。相同操作已有匹配回执时直接返回，跳过变更回调。审核接口返回 result_ref。
4. 响应不明确时先对照操作 ID，再回读候选和条目。前端遇到 TypeError 或包含“操作超时”的错误，会复用原请求再发一次。重新点击会生成新 ID。

| HTTP 结果 | 下一步 | 离线测试 |
| --- | --- | --- |
| 404 | 检查记录是否已清理，核对项目和 ID | test_legacy_cleanup_rollback_and_retry |
| 409 | 重新读取审核状态和 lock_version，检查相同操作 ID 是否对应不同内容 | test_concurrent_review、test_two_writers_one_winner |
| 422 | 查看 detail，核对必填字段、严格类型、枚举和多余字段 | test_review_history_and_replay 可作请求样例 |
| 504 或响应丢失 | 确认重发沿用同一操作 ID 和业务内容，核对回执 | test_same_operation_replays_once_even_after_reopen |

测试入口见 [test_api](../../backend/memory/test_api.py) 与 [test_storage](../../backend/memory/test_storage.py)。要验证异常没有留下半次写入，检查 test_exception_after_revision_rolls_back_everything 和 test_failed_commit_does_not_leave_a_receipt。
