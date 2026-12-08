---
id: bare-no-output-means-remote-nc-bound-not-docker
name: send_input 裸 [no output] 无报错：读工具源码区分本地 docker 与远程 nc 绑定，别归因 docker 未启动
description: pwn 投递返回裸 [no output] 且无任何 Error 前缀时，说明 connect+TLS+send+recv 全成功；用工具源码的返回形态区分本地 docker 运行与远程 nc 绑定，避免误判为 docker daemon 未启动。
tags: [pwn, harvested]
stage: search
domain: [pwn]
phase: expert
source: harvested
imported_at: 2026-12-03
---

# send_input 裸 [no output] 无报错：读工具源码区分本地 docker 与远程 nc 绑定，别归因 docker 未启动

## 触发信号

- pwn 题投递工具 `send_input(hex|text)` 对**任何**输入（含 benign 的 `"A\n"`、`"\n"`、`"hello\n"`）都返回**裸 `[no output]`**，前面**没有任何 `Error:` 前缀**。
- 同时二进制静态分析已完全确定：`main` 在 `gets` **之前**就无条件 `write(1, ...)` 打印 banner/提示符（如 `write(1,"-Warm Up-\n",10)` + `write(1,">",1)`）。于是「零字节输出」与「目标进程真的跑起来了」在逻辑上互斥。
- 团队开始归因「docker daemon 没启动 / Colima 没起 / 宿主是 arm64 跑不了 x86_64 ELF」，并去 `docker info`、`colima start`、找 qemu —— 方向跑偏。
- 沙箱内 `socket` 被拦（`PermissionError [Errno 1] Operation not permitted`，DNS `gaierror`），无法自己直连验证，进一步助长「基础设施坏了」的猜测。

## 步骤

1. **先读投递工具的源码，确认它到底绑到哪条路径**。同一仓库里常并存两个实现，返回形态完全不同：
   ```python
   # agent/tools/pwn_bin.py 里通常有两个 send_input 实现
   def run_x64(binary, stdin=b"", env=None, timeout=30) -> str:      # 本地 docker 运行
       ...
       return f"[exit {proc.returncode}]\n{text}" if text.strip() \
              else f"[exit {proc.returncode}, no output]"            # ← 带 [exit N, ...]

   def nc_send_input_tool(host, port) -> Tool:                        # 远程 nc/TLS
       def _connect():
           try: raw = socket.create_connection((host, port), timeout=15)
           except OSError as e: raise RuntimeError(f"connect {host}:{port} failed: {e}")
           try: sock = ctx.wrap_socket(raw, server_hostname=host)
           except (ssl.SSLError, OSError) as e: raise RuntimeError(f"TLS handshake failed: {e}")
           ...
       def handler(args):
           ...
           try: sock, banner = _connect()
           except RuntimeError as e: return f"Error: {e}"             # ← 连接/TLS 失败带 Error:
           ...
           return out.decode("utf-8","replace") or "[no output]"      # ← 裸 [no output]
   ```
2. **用返回形态做二分判定**（这是本卡的核心，一条 grep 就能定死）：
   | 返回形态 | 含义 |
   |---|---|
   | `[exit N, no output]` / `[exit N]\n...` | 走的是**本地 docker** 路径，进程真的跑了，N 是退出码 |
   | `Error: connect host:port failed: ...` | 远程路径，**socket 没连上** |
   | `Error: TLS handshake failed: ...` | 远程路径，连上了但 TLS 失败 |
   | **裸 `[no output]`** | 远程路径，**connect + TLS 握手 + 读 banner + sendall + recv 循环全部成功**，只是服务端一个字节都没回 |
3. **据此推翻「docker 未启动」**：裸 `[no output]` 只可能由 `nc_send_input_tool` 产生，而该函数在 docker 路径上根本不存在。所以 `docker info` 失败、`colima` 没起、宿主 arm64 跑不了 x86_64 ELF —— 这些**全是无关事实**，即使全为真也不解释当前现象。本次实测：`docker info` 确实报 `failed to connect to the docker API at unix:///var/run/docker.sock`，但 `send_input` 压根没走 docker，归因错误。
4. **把「进程没跑」与「stdout 没接到 socket」分开**，两者远程表现一致但处置不同：
   - 进程没跑（容器/实例未真正启动，或 `target not found` 类失效实例）→ 需要重开环境；
   - 进程跑了但 stdout 未接到 socket（服务端包装层没转发）→ 需要平台侧修；
   在沙箱无网络、无法自连的前提下，**不要**继续猜，直接带着「裸 `[no output]` + 工具源码行号」两条证据交接，说明这是环境/包装层问题而非 payload 问题。
5. **payload 侧不要因此改动**。既然静态已唯一确定偏移与目标地址，就保持 payload 不变（本次：`'A'*72 + p64(win)`，备选 `'A'*72 + p64(ret) + p64(win)` 做 SSE 对齐），并做槽位回读自检：
   ```python
   import struct
   pl = b'A'*72 + struct.pack('<Q', 0x40060d)
   assert struct.unpack('<Q', pl[72:80])[0] == 0x40060d
   ```
   通道恢复后原样投递即可，不必重新推演。

## 证据

- `agent/tools/pwn_bin.py` 中 `run_x64` 的唯一无输出返回是 `f"[exit {proc.returncode}, no output]"`（带 `[exit N,` 前缀），**不存在**裸 `[no output]` 分支。
- 同文件 `nc_send_input_tool.handler` 的返回集合为：`Error: hex was not valid` / `Error: payload too large` / `Error: {connect|TLS 错误}` / 裸 `"[no output]"`。裸 `[no output]` 位于 `_connect()` 成功之后、`sendall` 与 `recv` 循环之后。
- 本次实测：`send_input(text="A\n")`、`send_input(text="\n")`、`send_input(hex=<80B payload>)` 全部返回裸 `[no output]`，无任何 `Error:` 前缀 ⇒ 连接与 TLS 均成功。
- 反证：`run_python` 内 `socket.create_connection(("1.1.1.1",53))` → `PermissionError [Errno 1] Operation not permitted`，DNS → `gaierror`，说明沙箱无出口；但 `send_input` 在宿主侧执行，不受此限，故「沙箱无网络」不能推出「投递通道不可用」。

## 坑

- **别把 `[no output]` 和 `[exit N, no output]` 当同一件事**。前者是远程路径成功但服务端静默，后者是本地进程跑完无输出。差一个 `[exit N,` 前缀，归因完全相反。
- **别用 `docker info` / `colima` 的失败去解释裸 `[no output]`**。先确认工具绑定的是哪条路径，再决定要不要查 docker；顺序反了会白烧一整轮预算去装 qemu、起 VM。
- **别因为「沙箱 socket 被拦」就断定投递通道坏了**。投递工具在宿主侧运行，沙箱的 `PermissionError` 只证明「我不能自己连」，不证明「工具连不上」。
- **别在通道故障时反复改 payload**。静态已唯一确定偏移/地址时，改 payload 只会引入新变量；保持 payload 并做槽位回读自检，把问题定位在通道侧。
- 若服务端返回里出现 `target not found` 类文案，那是实例失效，属另一类问题（需重开环境），不要与「静默无输出」混为一谈。
