# CTF2 平台角色打题设计（待确认）

> 历史设计稿，保留当时的决策背景。 [返回文档索引](../README.md)

## 1. 目标

把 CTF2 平台做成**团队里的一个角色**（`kind=ctf2`），它用 MCP 工具 + `ctf2-platform` skill
亲自拿题、开靶机、提交 flag；backend controller 不再直接操作平台，只负责「接收打题命令 →
启动团队」。

## 2. 打题命令

用户点「开始打题」，选 **token（agent）+ 方向**。后端把它变成一条给团队长的命令：

```
用 token <index>（agent <name>）打 <direction> 方向的题：
1. 先 whoami 确认这个 agent 的配额（active_environments/max_environments）；
2. 若该 agent 环境已满（active >= max）或正在解题，推荐另一个空闲 token；
3. next_challenges 拿一道 <direction> 的题；
4. 有容器就 start_environment 打开靶机，拿 access_url；
5. 把题目描述、附件、靶机地址交给团队，安排侦察/专家解题；
6. 拿到 flag 后 submit_flag 提交。
```

## 3. CTF2 角色（team.py）

```python
{"id": "ctf2", "role": "worker", "kind": "ctf2", "name": "CTF2 平台",
 "directions": [], "skills": ["ctf2-platform"],
 "description": "CTF2 平台操作角色：whoami 查身份/配额、next_challenges 拿题、
   start_environment 开环境、submit_flag 提交 flag，只用 MCP 工具不碰解题"}
```

- `VALID_KINDS` 加 `ctf2`。
- ctf2 角色绑定的 skill：`ctf2-platform`（已移到 `backend/ctf2-platform/`，需挂到 skill_library 供检索）。

## 4. MCP 工具 → agent Tool

- 把 `backend/mcp_client.py` 的 MCP 会话（24 个 `ctf2_*` 工具）包装成 agent 的 `Tool`。
- 每个 token（agent）一个 `McpClient`（已按 token 缓存）。
- ctf2 角色的工具集 = 当前打题 token 对应的 MCP 工具 + `run_python`（算 flag 包装之类）。
- 工具 handler 调 `McpClient.call(tool, args)`；错误 `McpError` 原样透出给 agent 看。

## 5. 团队编排（agent/team.py）

ctf2 角色在团队里占**两个阶段**：

```
团队长接收打题命令
  → ctf2 角色（拿题阶段）：whoami → 空闲判断 → next_challenges → start_environment
     产出「题目描述 + 附件 + 靶机地址 + 建议方向」
  → 团队长据此安排侦察/探索/专家解题（现有流程不变）
  → 解出 flag
  → ctf2 角色（提交阶段）：submit_flag + log_note
```

关键：
- **拿题阶段**是解题前的前置（类似现在的侦察，但换成 ctf2 拿题）。
- **提交阶段**是解题后的收尾（类似现在的 report，但换成 ctf2 提交）。
- token 空闲判断：`whoami` 返回 `active_environments`；若当前 token 环境满或该 agent 已有 running session，ctf2 角色在返回里建议换空闲 token。

## 6. controller 的职责收缩

- `start_autosolve` 不再跑「拿题→开环境→spec」循环，改为：接收 token+方向 → 构造一个
  「打题 spec」（含 token index + direction）→ new_session 启动 worker。
- worker 里 `build_task` 对 category=ctf2（或打题 spec）不构造解题工具，而是把 MCP 工具
  交给团队长/ctf2 角色。
- `_submit_slot`/`_finalize_retry` 的 flag 提交逻辑由 ctf2 角色接管（agent 自己 submit_flag）。

## 7. 待确认

1. **ctf2 角色是否也参与「侦察/探索/专家」之外的其他阶段**？我设计它只在「拿题」和「提交」两个阶段出现。
2. **一道题解完后，是同一次打题会话里 ctf2 角色继续拿下一道**（循环打多道），还是每道题一个会话？我倾向「一次会话打一道，解完提交后结束」，保持现有 session 粒度。
3. **token 空闲判断的「正在解题」**：除了 `active_environments`，还要看「这个 agent 当前有没有 running 的 session」吗？（3 个 agent 独立，同一 agent 可并发多个 session 但环境配额共享）

这几点确认后我就开始实施。
