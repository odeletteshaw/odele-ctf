# 模块与流程调试指南

[文档索引](README.md) · [运行架构与方向入口](architecture.md)

先找到同一次运行中第一个偏离预期的地方。控制台用会话 ID 串联请求和状态；重试会复用 ID，需同时记下操作时间和当时的复盘轮数。记忆写入另用项目、操作 ID 和版本定位。

| 现象 | 第一处检查 | 下一步 |
| --- | --- | --- |
| 手动提交后列表没变化 | POST 是否返回 id，随后两次 GET 是否都成功 | [页面和 API](design/console.md) |
| 附件没出现、团队配置似乎没更新 | 在发出的 JSON 中核对路径数量和 team 字段是否存在 | [输入与配置](design/console.md) |
| 详情已更新，重启后进度不同 | 对照内存 state、保存时机与启动恢复规则 | [会话生命周期](design/sessions.md) |
| 重试后旧消息消失、继续时返回 409 | 核对 reviews 参数、reset 前的凭据解析 | [重试与复盘](design/sessions.md) |
| 进程结束但状态异常、报告缺事件 | 分开追踪 status、结束标记和报告历史 | [Worker 与资源释放](design/worker.md) |
| 记忆为空、重复提交或版本冲突 | 先查 mode，再对照 lock_version 与 operation_id | [记忆管理](design/memory-console.md) |

## 题型内部流程

**目标架构**见[独立题型验证与记忆系统接入方案](design/category-verification.md)。各篇开头给出差异、重构步骤和新增验收条件，后半部保留当前调用链。下方公共调用链、团队断点和时序图均描述当前版本。

各篇给出可下断点的源码行、函数名与离线用例。行号对应当前工作区，代码移动后按函数名定位。

- [AI · 独立对话会话](../agent/categories/ai/design.md)
- [Crypto · 已知答案与编码一致性](../agent/categories/crypto/design.md)
- [Forensics · 内嵌材料与工作目录](../agent/categories/forensics/design.md)
- [Generic · 扩展分类分派](../agent/categories/generic/design.md)
- [Misc · 文本与交互分支](../agent/categories/misc/design.md)
- [Pwn · 内存模拟进程](../agent/categories/pwn/design.md)
- [Reverse · 本地编译产物](../agent/categories/reverse/design.md)
- [Web · 本地回环服务](../agent/categories/web/design.md)

## 控制台公共调用链

| 入口 | 主进程断点 | 何时创建会话 |
| --- | --- | --- |
| 手动 | [doManual](../frontend/src/pages/PlayPage.jsx#L152) → [POST /api/manual](../backend/app.py#L367) → [Controller.manual_solve](../backend/controller.py#L488) | 标记 manual，缺省时补 team，立即 new_session 并返回 id |
| 平台 | [doStart](../frontend/src/pages/PlayPage.jsx#L120) → [POST /api/autosolve/start](../backend/app.py#L161) → Controller.start_autosolve → 后台 step → _autosolve_step → [_step_slot](../backend/controller.py#L614) | 先登记槽位，空闲槽位满足条件时才 new_session。观察 phase 从 idle 变为 solving |

两者经 [Session.start](../backend/manager.py#L101) 启动 worker_main → [_run_session](../backend/worker.py#L78)。manual 或平台凭据使 local_runner 跳过本地题单。控制台调试子进程时要附加到 Worker；下列各篇的模拟测试可在单进程内直接进入 worker_main。

1. **先看分支。** Crypto 在 [worker.py:95](../backend/worker.py#L95) 走专有校验。普通手动任务先 build_task，非空团队才进入 run_team。普通平台任务先 prepare_platform，随后即使团队为空也进入 run_team；缺接题角色时在 [team.py:1222](../agent/team.py#L1222) 提前返回。
2. **确认输入来源。** [Intake.manual 与 Intake.platform](../agent/materials.py#L28) 分别读取请求规格和取回上下文。平台取题先看 error 与 challenge_id，fetch/end 也可能代表失败。再看 [team.py:1310](../agent/team.py#L1310) 的请求方向、实际方向和附件失败数。下载不完整会先停止。仅记录类型、布尔值和数量，避免输出完整上下文或凭据。
3. **核对节点。** [Intake.handles](../agent/materials.py#L42) 要求方向提供 materials、输入非具名且无远程目标，再应用方向自己的条件。材料分支经 Materials.read → finish 直接返回。缺成员、空回复或 MISSING 标记会设置 blocked，后续 read 会短路。平台 [document_preview](../agent/materials.py#L56) 仅预览任务目录直属、非符号链接、至多 8192 字节的 UTF-8 文档。
4. **区分状态与完成。** 普通路径在 [worker.py:186](../backend/worker.py#L186) 优先读取平台回执，否则按已知答案或结果是否存在决定状态。随后发送 status，有报告再发 writeup。资源关闭后发送 __done__。平台槽位在 [controller.py:622](../backend/controller.py#L622) 看到 done 后计数并回到 idle；带题目 ID 的非 solved 会话还会记入失败列表。

各篇的测试使用模拟取题和模型，跳过浏览器及真实平台。兼容分支的 [test_compatibility_boundaries](../agent/test_platform_dispatch.py#L93) 在构建器替身处故意触发 AssertionError，以验证路由边界。

## 团队编排公共断点

先看调用栈。六个材料方向从 selected.materials 返回，Crypto 从 verify_session 返回，只有兼容团队流程进入通用状态图。各题型文档末尾列出相应角色、卡片、工具、节点和测试。

### 材料节点

| 调用位置 | 检查方法 |
| --- | --- |
| [team_for_category](../agent/team_config.py#L183) → [run_team](../agent/team.py#L1320) | 方向为空的成员可跨方向使用，匹配成员被深复制。平台材料从 saved_team 按实际分类重新选择，不沿用第一次过滤后的名单 |
| [Materials.read](../agent/materials.py#L104) | 先试指定 ID，允许 recon、expert、custom、worker 四种 kind。按 kind 回退时优先取有方向绑定的匹配成员，再取通用成员。缺成员时发 stop，此时尚无该节点的 start |
| [工具检查](../agent/materials.py#L121) → [读卡](../agent/materials.py#L129) | 从候选工具中筛选，核对名称集合和数量。空 allowed 表示无工具。通过后读 material_skills，stage 消息列出卡名和工具名。工具校验失败时已有 start，尚无读卡消息 |
| [上下文组装](../agent/materials.py#L132) | system 只含当前职责、材料处理要求与当前卡。user 由本轮 prompt 和之前的 notes 拼成。平台跨方向分派时从 challenge_info 及可用的附件预览组装 prompt |
| [run_loop](../agent/materials.py#L142) → [保存记录](../agent/materials.py#L155) | 每个节点新建 managed_chat，轮次上限取配置与 20 的较小值，期限 900 秒。非分析节点先遮蔽答案，再把最多 4000 字符写入 notes；角色结束摘要最多 240 字符 |
| [结束判断](../agent/materials.py#L151) → [finish](../agent/materials.py#L165) | 空回复或 MISSING 会置 blocked，本次仍可能发 end。已有阻断原因或答案时，后续 read 在入口返回。finish 汇集 notes 和阻断原因 |

在 [role_event](../agent/team.py#L1189) 查看原始 node 和 role_id。前者标识步骤，后者标识成员，同一人可以承担多个步骤。会话的 [roles 展示列表](../backend/manager.py#L253) 不保留全部原始字段。调试时记录节点名、成员 ID、工具名、卡名和长度即可。

### 兼容团队的状态图

1. **计划与名单。** [团队长](../agent/team.py#L1367)收到技能摘要和角色名单。[_clean_nodes](../agent/team.py#L214) 清理计划，过滤不存在的角色和系统专用角色，修正重复 ID 并移除无效依赖。原始计划与实际执行列表可能不同。
2. **技能与工具。** [resolve](../agent/skills.py#L207) 按分类筛选，再按选择器匹配。[_run_node](../agent/team.py#L448) 分别构建索引、查询工具和内联剧本，详见[技能卡加载](design/skill-card-loading.md)。在 [role_system 组装前](../agent/team.py#L467) 对照成员 kind 和 node_tools；报告角色不继承任务工具，其他角色的最终列表也可能在后续追加。用模拟测试检查实际传入的名称。
3. **上下文。** [执行节点](../agent/team.py#L1494)从已完成依赖取文本、结构化结果和事件摘要。报告与归纳角色可见所有已完成输出，报告另带阶段记录。节点返回时在[同一把锁下](../agent/team.py#L1542)按 ID 更新三份记录。缺上下文时依次查 depends_on、context_ids、outputs 的键。
4. **流转。** [状态图](../agent/team.py#L1734)执行 execute → route，再按 route_action 进入 lead_plan、ask_user 或结束。重新计划后回到 execute。方向的 stages 在 [node_route](../agent/team.py#L1682) 中迭代，与材料角色的顺序调用分开观察。

## 跟踪一次手动会话

```mermaid
sequenceDiagram
    participant UI as PlayPage
    participant API as FastAPI
    participant S as Controller / Manager
    participant W as Worker
    participant DB as SQLite
    UI->>API: POST /api/manual
    API->>S: manual_solve → new_session
    S->>W: Session.start
    S->>DB: save
    API-->>UI: id
    loop 后台线程每轮完成后等待 0.5 秒
        S->>S: step → drain_all → Session.drain
        opt 有变化且满足保存条件
            S->>DB: save
        end
    end
    UI->>API: GET /api/sessions/{id}
    API->>S: 读取内存会话
    API-->>UI: 详情字段
```

队列独立于 HTTP。Worker 可以在首次保存前发出事件，主进程在 drain 时才应用它们。详情取自内存，验证持久化要另查保存与重载。命令行评测没有这条页面链路，入口见[运行架构](architecture.md)。

## 隔离回归

在 odele-ctf 根目录执行。导入 [settings](../backend/settings.py) 就会连接数据库，[db.connect](../backend/db.py) 可能迁移旧会话。即使测试内部建临时库，也要在 Python 启动前指定独立路径。以下命令使用临时目录，进程退出时清理。

```sh
.venv/bin/python -W error::ResourceWarning - <<'PY'
import os, subprocess, sys, tempfile
with tempfile.TemporaryDirectory() as root:
    env = dict(os.environ, ODELE_DB=os.path.join(root, "sessions.db"))
    subprocess.run([
        sys.executable, "-W", "error::ResourceWarning", "-m", "unittest",
        "backend.test_reviews", "backend.test_session_keys",
        "backend.test_worker_runtime", "backend.memory.test_storage",
        "backend.memory.test_api",
    ], env=env, check=True)
PY
```

预期 unittest 以 OK 结束。定位单一问题时可把模块列表缩到对应专题列出的测试。此组覆盖后端契约，浏览器刷新和真实服务连接需单独验证。

记录问题时附上代码版本、本地改动、入口、时间、脱敏 ID、预期与实际状态、首个异常位置和最小复现。不要粘贴完整 spec、请求体、数据库、凭据、附件内容或对话原文。
