# A3-2 历史派生文本与用户新输入

本次覆盖受信宿主的无工具 memory-task 入口。每个 Job 在拼接之前登记输入来源。来源缺失、授权不完整或上游失效时停止相关请求。历史展示文字不会自动成为模型输入。

## 宿主接口变化

[输入片段](../../backend/memory/inputs.py)是宿主内存对象。原先的 Job(prompt=字符串) 与 report=字节串不再接受。任务的 prompt 须为非空片段元组，原始结构化报告须作为独立用户输入片段提供。只迁移已知来源的调用方，不把存量混合文本整体标为用户输入。

- 用户主动提交时，宿主在任何系统加工之前调用 capture_user(project, node, event_id, text)。事件 ID 来自受信输入通道，重放同一次请求须沿用原值。项目与目标节点必须匹配。独立输入与历史输出同名时仍按用户输入处理。
- 系统使用已完成的输出时，调用 [Manager.task_output](../../backend/manager.py#L576)。只从本次交付的原始输出及有效确认创建片段。修改展示副本不会改变该片段。重启后缺少原始输出时拒绝以展示摘要代替。
- 原样引用可直接使用该片段。包装、拼接或转述调用 transform(render, *sources)，把全部参与的系统来源列入参数。render 只做本地纯文本处理，不从闭包或缓存读取其他历史。重复变换继承全部确认 ID。混合用户和系统内容时保留分段。
- [Job.prepare](../../backend/memory/session_tasks.py)收集所有确认引用并自动设置 Access.history。调用方另行指定的引用必须完全一致。原始字段提炼仅接受显式原件。系统输出不能作为新的独立原件送审。

示例假设宿主已取得可信用户事件、已完成的来源会话及节点授权。

```python
from backend.memory.inputs import capture_user, transform
from backend.memory.session_tasks import Job

question = capture_user(access.project, "reader", event_id, user_text)
previous = manager.task_output(source_session, "first")
summary = transform(lambda text: f"上一轮摘要「{text}」", previous)
job = Job("reader", (question, summary), access)
```

## 复核与限制

步骤修订摘要覆盖来源、顺序、文本摘要、访问范围及模型。同一 request_id 将同名用户输入替换为系统输出会冲突。旧版检查点缺少新摘要，无法证明一致时须用已确认来源重新组装并显式重试。禁止通过省略来源强行继续。

[IPC](../../backend/memory/ipc.py)对 memory-task 拒绝无来源策略，交付 Worker 前复核片段、分隔符和最终文本。开批、组装、发送前、返回后和发布时沿用授权及依赖校验。来自多个确认的摘要只要有一项撤销或无权读取就会被阻止。正在执行的批次中，已送达的请求无法追回，整批确认仍须符合发布条件。未新增原文持久化。已有离线脚本的低层协议仍保留原样输出匹配。

来源保证依赖受信宿主正确识别用户事件并列出全部系统输入。程序不能凭字面内容判断一个字符串是用户主动重输，还是有人把存量摘要误报为新输入。capture_user 不应暴露为允许客户端自由指定来源类别的接口。未对外部缓存或未接入的其他生产出口作保证。

## 离线复测

[第三次审计原始结果](p1-audit-3/results.json)保留。[复测脚本](p1-audit-3/probe.py)将正常查询迁移为用户事件，误用用例仍直接传入裸字符串。[复测结果](p1-audit-3/retest-inputs.json)中单节点与团队的 exact、inline 均为 rejected，继续和重试没有再次发送旧标记。

[专项测试](../../backend/memory/test_task_inputs.py)另用真实 spawn Worker 和本地模拟传输在临时目录检查最终发送文本。

| 场景 | 实测 |
|---|---|
| 原样、前缀拼接、嵌套 JSON、无原词转述、跨会话多代派生 | 撤销并重开 Manager 后均未送达 |
| 用户主动输入同名文字、带前缀句子或同义句 | 按原文送达，没有已撤销版本的发送记录 |
| 两个来源拼接 | 授权充分时送达，漏报、授权不足或一个来源撤销时停止 |
| 团队准备后、后一个节点发送前撤销 | 仅先前独立节点已发送，整批不发布 |
| 同一启动 ID 更换来源、跨节点使用用户事件、混入裸文本、派生报告充当原件 | 拒绝 |

从项目根目录复核。

```sh
export ODELE_DB=:memory: ODELE_MEMORY_MODE=auto HF_HUB_OFFLINE=1 DEEPSEEK_API_KEY='' CTF_API_KEY=''
.venv/bin/python -m unittest backend.memory.test_task_inputs -v
PYTHONPATH=. .venv/bin/python docs/design/p1-audit-3/probe.py
```
