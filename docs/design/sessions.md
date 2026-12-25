# 会话状态、复盘与恢复

[调试总览](../design.md) · [Controller](../../backend/controller.py) · [Session 与 Manager](../../backend/manager.py) · [队列事件](worker.md)

## 先判断当前处在哪一步

| 断点 | 状态变化 | 判断依据 |
| --- | --- | --- |
| Manager.new_session | 先 start，再追加到 sessions、设 active、保存 | 如果 start 抛错，检查创建调用栈，列表可能还没有这条记录 |
| new_pending_session | 占位会话以 preparing 保存 | start_pending_session 解析凭据、替换 spec 后才调用 start |
| Session.start | 创建子进程对象，写 started_at 和 running，随后调用进程 start | is_running() 只看 status 为 running 且 done 为假，不检查进程存活 |
| Session.drain | status 事件更新业务结果，__done__ 设置 done | 两者可在不同轮次到达。若 done 为真却仍显示 running，检查最后的 status |
| Session.stop | 普通会话终止进程，写 cancelled 和 done | 偏好审核走独立停止信号，不能套用普通会话的完成时机 |

[应用后台线程](../../backend/app.py)每次执行 Controller.step 后等待 0.5 秒。step 依次执行 drain_all、_check_target_gone、_autosolve_step。发生异常时看后端 traceback，前一步抛错会跳过该轮余下步骤。页面轮询独立运行。

## 为什么同一 ID 下的内容会变化

下表中的操作均为 POST，路径前缀为 `/api/sessions/{id}`。

| 操作 | 分支与副作用 | 复查位置 |
| --- | --- | --- |
| /guidance | is_running 为真时入指导队列并记录输入。否则把补充写入 context，生成 prior_attempts，重置后启动新一轮 | 先看 is_running，再比较 reviews 长度 |
| /reply | 写回复队列并记录用户消息 | 返回 ok 只表示控制器接受，等待 mention 的后续状态 |
| /approve | 把 node 和 approved 放入审批队列 | 用相同 node 对照 approval 事件，布尔值应按 JSON 布尔类型发送 |
| /retry | 复制规格，生成复盘，保留当前消息窗口内的用户消息，重建队列并启动 | 偏好审核不支持此入口，当前接口同找不到会话一样返回 404 |

重试和非运行态继续都先解析平台凭据，再 reset。缺原主凭据时 [MissingSessionToken](../../backend/session_tokens.py) 映射为 HTTP 409，旧轮次应仍在。检查引用是否能匹配原账号，不要依赖列表位置。

Session.reset 保留 ID，将上一轮 status、error、inputs、writeup、summaries 追加到 reviews，清空当前 transcript 并换新队列。reviews 是展示历史，prior_attempts 是传入下一轮的摘要。两者都不等于逐事件备份。验证时用 [test_retry_continue_restore](../../backend/test_reviews.py) 对照超过消息窗口后仍保留的输入。

## 内存、落盘和重新打开

1. Manager.drain_all 比较 drain 前后的 done。首次从假变真会调用 _remember 并立即保存。其他进度只有本轮 dirty 且距上次节流保存至少 2 秒时才保存。若之后一直空闲，没有定时补写保证。显式 save 也可触发落盘。
2. Manager._save 遍历所有会话。已加载的会话整行写入并更新 updated_at，因此更新时间不能精确定位某条事件。未加载的会话仅改元数据、spec 与 state，保留 transcript 和 updated_at。
3. Session.from_row 合并默认值并延迟加载 transcript。落盘为 running 或 preparing 的会话恢复成 cancelled、done=true，并标记旧环境。重启没有接续原进程。检查延迟历史时看 Manager.load_transcript，普通详情响应本来就省略它。

离线回归见[总览](../design.md)中的 backend.test_reviews 和 [backend.test_session_keys](../../backend/test_session_keys.py)。重点看 test_recover_interrupted_session_without_rewriting_transcript 与 test_removed_primary_does_not_reset_or_use_another_account。
