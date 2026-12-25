# 角色执行模型：为什么「角色」不是 subagent（现状梳理，待改）

> 历史设计稿，保留当时的决策背景。 [返回文档索引](../README.md)

## 1. 结论先说

当前团队里的每一个角色（团队长 / 侦察员 / 探索者 / 方向专家 / ctf2 / 收割员 / 报告员）
**都不是独立的 subagent（不是独立进程、也不是独立 Agent 实例）**。

它们本质上是**同一个 worker 子进程里、用同一套 `run_loop` 机制反复发起的一次 LLM
tool-calling 循环**，角色之间的差别只有三点：system prompt、工具集、上下文。

真正的进程边界只有一层：**1 个会话 = 1 个 worker 子进程**。

## 2. 一个角色到底是怎么跑的

入口链：

```
backend.manager.Session.start()          → mp spawn 起 worker 子进程（backend/manager.py:86）
  backend.worker.worker_main()           → 调 agent.team.run_team()
    agent.team.run_team()                → 团队长 plan → execute(DAG 节点)
      agent.team._execute_node()         → 一个节点一个角色
        agent.team._run_node()           → 拼角色 prompt + 选工具 + 拼上下文
          agent.loop.run_loop()          → 一个 OpenAI 风格 tool-calling 循环
```

关键点（agent/team.py:475-480）：

```python
chat = chat_fn(model)                       # 每次为这个角色新建一个 OpenAI client
final_text, calls = run_loop(
    chat, node_tools, role_system, role_user, min(max_turns, 20),
    on_event=..., guidance=..., flag_pattern=..., persist=False, ...)
```

- `chat_fn(model)` 在 agent/loop.py:434 里是 `OpenAI(...)` **每次新建一个 client**，
  所以每个角色有自己的 HTTP client，但连的是同一个 DeepSeek key / base。
- `run_loop`（agent/loop.py:157）就是一个标准的 tool loop：模型输出 tool_call →
  执行工具 → 把结果喂回去 → 直到模型给最终文本或回合耗尽。

所以「一个角色」=「一次带工具的 LLM 对话」，不是 Agent SDK 里的 subagent。

## 3. 角色三要素：角色差在哪

`_run_node`（agent/team.py:377）里，按 `member["kind"]` 拼三样东西：

| 要素 | 作用 | 例子 |
|---|---|---|
| `role_system` | 角色职责/边界 prompt | recon「只摸清不利用」、explorer「只推演不碰目标」、ctf2「只操作平台不解题」 |
| `node_tools` | 该角色能用的工具 | recon 用 http_request，pwn 专家用 send_input+disassemble，ctf2 用 ctf2_* MCP，报告员只有 ask_user |
| `role_user` | 上下文 = 用户命令 + 计划 + 本节点任务 + 依赖节点的输出/执行记录 | 专家能看到侦察员的事实清单 |

角色间的「交接」靠的是**把上游节点的 final_text + 执行记录塞进下游节点的 prompt**，
不是 subagent 那种结构化的 handoff。

## 4. 并行是怎么来的

`execute()`（agent/team.py:668）按「波次」执行：

```python
remaining = list(_topo(plan_nodes, done=set(outputs)))
while remaining:
    wave = [n for n in remaining if all(d in outputs or d in skipped for d in n["depends_on"])]
    ...
    with ThreadPoolExecutor(max_workers=len(wave)) as pool:
        wave_results = list(pool.map(lambda n: _execute_node(n, extra_context), wave))
```

同一波次内、依赖已满足的节点，用 `ThreadPoolExecutor` **多线程并发**跑（比如「首批专家」
和「探索者」同一波同时进行）。但它们共享同一个进程、同一个模型，只是各自一个 `run_loop`
在各自线程里推进。

## 5. 真正的进程边界：worker

唯一的进程隔离在 `backend/manager.py`：

```python
_CTX = mp.get_context("spawn")     # macOS 上用 spawn，worker 是全新进程

def start(self):
    self._proc = _CTX.Process(target=worker_main, args=(self.spec, self.events, ...), daemon=True)
    self._proc.start()
```

- 1 个会话 = 1 个 spawn 出来的 worker 子进程。
- worker 进程内部跑整个团队（所有角色、所有 `run_loop`、线程并行）。
- 好处：单个会话崩溃/挂起不会拖垮后端；缺点：**一个会话内部，角色之间没有任何隔离**。

## 6. 和真正 subagent 的对比

| | 现状（角色 = run_loop） | 真正的 subagent（如 Claude Code 的 Agent / SDK 的 Task） |
|---|---|---|
| 隔离 | 同一进程，共享一切 | 独立上下文窗口（甚至独立进程） |
| 上下文 | 角色靠「上游输出拼进 prompt」交接 | 结构化 handoff，subagent 只回传结果摘要 |
| 工具 | 每个角色一套工具，由 `_run_node` 现拼 | 每个 subagent 独立定义 |
| 并行 | 同一波次多线程并发 | 通常独立并发 |
| 故障域 | 一个角色卡住 = 整个会话卡住（昨晚 bjdctf 卡死） | subagent 超时可单独中止/重试 |
| 调度 | 团队长规划 DAG，一个函数顺序/波次推进 | 独立 scheduler |

## 7. 改造成真 subagent 的方向（供讨论，未做）

如果要把每个角色变成真正的 subagent，大致有几档：

1. **最小改动（进程内隔离，不改架构）**：给 `run_loop` 加**单次节点超时/看门狗**——一个角色
   超过 N 分钟无产出就中止该节点、上报失败并让团队长重规划。这是解决「bjdctf 卡死整会话」最省事的做法。
2. **角色独立上下文**：把每个角色的 `run_loop` 包成带「只回传摘要 + 结构化结果」的调用，
   降低角色间 prompt 拼接的上下文膨胀。
3. **角色独立 worker 进程**：每个节点 spawn 一个子进程（代价：冷启动重、跨进程通信复杂、token 调度
   要重做）。
4. **接 Agent SDK 的 subagent/Task**：把角色直接映射成 SDK 的 subagent，交给 SDK 做调度/并行/超时。

建议先从第 1 档开始（改动小、收益直接），再评估要不要上 3/4。
