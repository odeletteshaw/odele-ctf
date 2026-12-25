# 页面、请求与配置

[调试总览](../design.md) · [路由表](../../frontend/src/App.jsx) · [请求封装](../../frontend/src/api.js) · [后端接口](../../backend/app.py)

## 从输入到会话 ID

1. 当前首页挂载 [PlayPage](../../frontend/src/pages/PlayPage.jsx)。在 doManual 检查 dir、literal、paths.length。仓库中的 ManualPage 没有挂到当前路由，在那里下断点不会命中首页操作。
2. literal 为真时保留原文，urls 与 attachments 都为空。普通输入从文本匹配路径，支持以 /Users/、/home/、/root/ 或 ~/ 开头的路径，空白会截断匹配。浏览器发送路径字符串，文件须能由后端读取。若请求里已有路径，再查 [build_task](../../agent/taskbuilder.py) 的 prepare_attachments。
3. manualSolve 发送 `POST /api/manual`，JSON 包含 spec 和 title。后端给空标题补分类或 manual，Controller.manual_solve 复制规格、设置 manual 标记，用 setdefault 补 team。显式空列表会保留。
4. 返回的 id 用于 [会话详情](sessions.md)。若没有 POST，检查表单提前返回条件。若已有 id，先查列表响应中是否含该 id，避免重复提交产生新会话。

## 页面为什么没有刷新

开发环境由 [Vite](../../frontend/vite.config.js) 将 /api 和 /ws 从 5173 转到 8765。用浏览器 Network 保留请求记录，分别观察下列通道。

| 页面或通道 | 触发与数据 | 怎么判读 |
| --- | --- | --- |
| 首页列表 | 挂载、changed 消息或 5 秒定时器触发 refresh | /api/sessions 和 /api/autosolve/slots 用 Promise.all 合并。任一失败都会跳过两次 set，catch 保留旧画面 |
| /ws | 服务端约每 0.5 秒比较 controller.version，变化时发 changed | 只通知重新拉取。drain_all 本身不递增版本，不能期待每个事件都有一帧 |
| 首页账号状态 | refreshTokens 独立刷新，定时周期 30 秒 | 与列表比较时先核对响应时间 |
| [详情页](../../frontend/src/pages/SessionPage.jsx) | ID 或复盘开关改变时请求，另每 3 秒刷新 | 普通详情省略 transcript、thinking 和 reviews。复盘页签请求带 reviews=true，空数组表示暂时没有历史轮次 |

若 HTTP 200 但画面滞后，按响应完成顺序核对 ID 和页签。列表只含摘要，pending_approvals 和 pending_mentions 从当前数组中统计。详情另有 roles、messages、error 等，具体字段见 session_detail_to_dict。非成功响应由 api 依次读取 error、detail、statusText。

## 团队和配置何时生效

- [/team](../../frontend/src/pages/TeamPage.jsx) 通过 GET/POST /api/team 读取或保存 members。先回读 [load_team](../../backend/team.py) 的结果，再检查新会话 spec 是否自带 team。重试复制旧 spec，不能据此判断刚保存的团队是否生效。卡片展示另见[技能卡加载](skill-card-loading.md)。
- [/config](../../frontend/src/pages/ConfigPage.jsx) 的模型配置由 [settings](../../backend/settings.py) 管理。应用初始化执行 apply_model_settings。Session.start 只在 use_direction_key 为真时按方向重新查找密钥。对比新旧会话时记录方向和绑定标记即可。
