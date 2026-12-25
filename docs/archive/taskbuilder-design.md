# taskbuilder 任务创建流程设计（v2：统一模型）

> 历史设计稿，保留当时的决策背景。 [返回文档索引](../README.md)

## 1. 目标

把 `_benchmark` / `_custom` 两套分派收敛成**一套**：本地 benchmark 题和平台 custom 题走同一个 `build_task`，只是「known_flag 有无」和「目标形态」不同。

## 2. 统一 spec

```python
{
  "kind": "benchmark" | "custom",   # 只决定评测方式，不再决定工具组装
  "category": "pwn",                # 方向（web/crypto/misc/forensics/pwn/reverse/ai/...）
  "name": "real_ret2win",           # benchmark 特有：challenge 模块名
  "known_flag": "flag{...}",        # benchmark 有；custom 为 None（平台确认）
  "title": "...",
  "description": "...",
  "targets": ["http://...:80"],     # 远程目标（HTTP URL 或 host:port）
  "attachments": ["/path/..."],     # 附件路径
  "remote_service": True/False,     # 显式：pwn/reverse 是否远程服务（nc）
}
```

## 3. 统一流程

```
build_task(spec)
  1. 若 kind == "benchmark"：import challenge 模块，调 make/start(known_flag) 得到
     「活资源」（本地 server / Process / 编译二进制 / defender / 题面文本），
     把它们填充进统一的目标上下文（见 §4）。
  2. 统一附件处理：附件复制到项目根下的 .task-runs/<id>/（Colima 挂载 /Users），
     清理文件名，内联小文本到 attachment_block。
  3. 统一按 category 查「工具组装表」组装 tools。
  4. 统一 cleanup：一个函数清理所有活资源 + workdir。
```

## 4. 统一的目标上下文（内部，非 pickle）

```python
@dataclass
class TargetCtx:
    category: str
    known_flag: str | None
    title: str
    description: str
    targets: list[str]                  # 远程目标
    attachments: list[Path]             # 已落盘的附件（文件名已清理）
    remote_service: tuple[str,int] | None  # 显式远程服务（pwn/reverse nc）
    local_binary: Path | None           # 本地二进制（reverse/pwn 编译）
    local_process: Any | None           # 本地模拟进程（benchmark pwn）
    local_server: Any | None            # 本地 HTTP server（benchmark web）
    defender: Any | None                # ai defender
    workspace: Path | None              # workdir（附件/下载文件）
    attachment_block: str               # 内联附件的题面片段
```

## 5. 工具组装表（一套）

每个 category 一个 builder，接收 `TargetCtx` 返回 `(tools, system, user, cleanup 资源)`：

| category | 工具 | 依据的 ctx 字段 |
|---|---|---|
| web | http_request / http_batch / download_file / tcp_request / run_python | targets + workspace |
| crypto / misc | run_python | workspace（附件） |
| forensics | run_python | workspace（附件） |
| pwn | disassemble / run_binary / send_input / run_python | local_binary 或 remote_service |
| reverse | disassemble / run_binary / run_python | local_binary |
| ai | send_message / run_python | defender |
| cloud/blockchain/... (EXTRA) | generic.target_tools 或 text_tools | targets + workspace |

其中 pwn 的 `send_input` 根据 ctx 显式分派：
- `remote_service` 非空 → `nc_send_input_tool(host, port)`（TLS 交互式 nc 连远程）
- 否则 → `send_input_tool(local_binary)`（本地 docker 跑二进制）

## 6. workdir / docker 挂载 / 清理（集中一处）

- 所有临时文件统一放 **项目根下 `.task-runs/<uuid>/`**（`/Users/.../ctf-base/.task-runs/...`），
  Colima 挂载了 /Users，docker 的 `-v <workdir>:/work` 直接可用，不再有 `/var/folders` 和
  `.pwn-runs` 两套。
- 附件、编译产物、下载文件都落在这个 workdir 里。
- `cleanup` 收敛成一个 `_cleanup(ctx)`：关 client / shutdown server / 删 workdir / 关 defender，
  全部集中。

## 7. 保留 benchmark，但收敛

- benchmark 题模块（`agent/categories/*/challenges/*.py`）的 `make/start` 接口**不变**。
- 只是它们在 `build_task` 里被调用的方式统一：`make/start` 返回的活资源填进 `TargetCtx`，
  和平台题走**同一个工具组装表**。
- benchmark 的价值（离线评测、能力边界标定）完全保留，代码只有一套组装。

## 8. 待你确认的点

1. **`category` 还是 `direction` 命名**：现在 benchmark 用 `category`、custom 也用 `category`，
   统一后建议都叫 `direction`（和 team.py 的角色 `directions` 一致），你意下如何？
2. **`remote_service` 字段**：是布尔（有没有远程），还是直接存 `("host", port)`？
   我倾向后者——显式且无歧义。
3. **benchmark 的 `name` 字段**：保留 `kind: benchmark` + `name`，还是合并进 category 体系？
