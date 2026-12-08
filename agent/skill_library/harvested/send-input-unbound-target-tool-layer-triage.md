---
id: send-input-unbound-target-tool-layer-triage
name: 远程投递工具报「地址还没拿到」：工具层未绑定，不是靶机故障，止损并交接
description: send_input 类工具返回「远程服务地址还没拿到」时，用三条互斥证据判定为工具层未绑定目标，停止重试并产出恢复即用交付物
tags: [pwn, harvested]
stage: search
domain: [pwn]
phase: expert
source: harvested
imported_at: 2026-12-03
---

# 远程投递工具报「地址还没拿到」：工具层未绑定，不是靶机故障，止损并交接

## 触发信号

- 远程投递工具（`send_input` / `tcp_request` 等）返回**工具层中文报错**，形如 `Error: 远程服务地址还没拿到（等 ctf2 拿题并开环境后）`。
- 报错里**不含任何网络层标记**：没有 `timeout` / `refused` / `reset` / `EOF` / `HTTP/` / 状态码 / banner 字节。说明 socket 从未打开，失败发生在「目标解析」而非「连接」。
- 与此同时，平台侧 `get_environment` 明确返回 `status=running`、`access_ready=true`、`access_url=<host:port>`、`nc_ssl=true` —— **环境是活的，地址是有的**。
- 团队开始怀疑「靶机挂了」「地址错了」「要重开环境」，准备去 `start_challenge_environment` 重开或换 token。

## 步骤

1. **先并列三条互斥事实，别急着归因**：
   - 平台：`get_environment` → `running` + `access_url` 存在（环境正常）；
   - 工具：`send_input` → 「地址还没拿到」（工具侧无目标）；
   - 沙箱：`run_python` 里 `socket` 被拦（见步骤 2）。
   三者同时成立 ⇒ 缺口在**工具与平台之间的绑定**，不在靶机、不在载荷、不在 token。
2. **用 run_python 证明沙箱无网络出口**，把「能不能自己连」这条路彻底关掉（否则会反复尝试直连）：
   ```python
   import socket
   for h, p in [("8.8.8.8", 53), ("1.1.1.1", 443)]:
       try:
           s = socket.create_connection((h, p), timeout=3); print(h, "OK"); s.close()
       except Exception as e:
           print(h, "ERR", type(e).__name__, e)   # PermissionError [Errno 1] Operation not permitted
   try:
       print(socket.getaddrinfo("example.com", 80)[:1])
   except Exception as e:
       print("DNS ERR", type(e).__name__, e)      # gaierror [Errno 8] nodename nor servname provided
   ```
   实测：`8.8.8.8:53` 与 `1.1.1.1:443` 均 `PermissionError [Errno 1] Operation not permitted`（socket 系统调用被整体拦截），DNS 解析 `gaierror [Errno 8]`。**注意区分**：`Operation not permitted` 是沙箱策略拦截，`Connection refused/timeout` 才是网络可达但端口不通——两者归因完全不同。
3. **确认本地没有任何地址缓存**，排除「配置就在磁盘上只是没读」：
   ```python
   import os
   hits = []
   for d in os.listdir('..'):
       p = os.path.join('..', d)
       if not os.path.isdir(p): continue
       for f in os.listdir(p):
           fp = os.path.join(p, f)
           if not os.path.isfile(fp) or os.path.getsize(fp) > 2_000_000: continue
           txt = open(fp, 'rb').read().decode('utf-8', 'replace')
           if any(k in txt for k in ('access_url', 'nc_ssl', 'send_input')):
               hits.append((d, f))
   print(hits)
   print({k: v for k, v in os.environ.items() if 'CTF' in k.upper() or 'TARGET' in k.upper()})
   ```
   本次命中项全部是**自己上一轮写的 `snippet_*.py`**（脚本里含这些关键字），环境变量为空 ⇒ 无平台配置缓存。判据：命中文件名形如 `snippet_<hex>.py` 且内容就是自己的代码，即假阳性。
4. **立即停止重试**。同一 `send_input` 连续多次返回同一句报错，换 `text` / `hex` 两种模式、换命令内容（`id` / `echo` / `cat /flag`）结果完全一致 —— 载荷与结果无关，继续发只是制造「试过了」的假进度。
5. **产出「恢复即用」交付物**，把卡点变成一条可执行的待办：
   - 明确写出「利用链已确认、只差投递通道」，避免下游误判为「利用失败」；
   - 预置一条**批量探测命令**（用 `;` 串联，单条失败不中断），环境一绑定即可一次打完：
     `cat /flag; cat /flag.txt; ls -la /; env | grep -i flag; find / -maxdepth 3 -iname '*flag*' 2>/dev/null`
   - 标注环境 `expires_at` 剩余时间，提醒在过期前完成投递。
6. **交接时点名「谁具备该工具」**：本节点工具集不含 `send_input`（或含但未绑定）时，必须由具备该工具且已绑定该环境的节点执行投递，而不是本节点反复重试。

## 证据

- `send_input(text="id; ls -la /; cat /flag; ...")` → `Error: 远程服务地址还没拿到（等 ctf2 拿题并开环境后）`；换 `hex` 模式、换 `echo HELLO` 短命令，返回**同一句**报错。
- 平台侧同一时刻：`get_environment` → `{"access_ready": true, "access_type": "tcp", "access_url": "<host>:<port>", "nc_ssl": true, "status": "running", "remaining_seconds": 3242}`。
- 沙箱：`8.8.8.8:53` → `PermissionError [Errno 1] Operation not permitted`；`1.1.1.1:443` → 同上；`getaddrinfo` → `gaierror [Errno 8]`。
- 磁盘扫描：命中项均为 `snippet_*.py`（自身脚本），`os.environ` 中无 `CTF/TARGET/HOST/PORT` 相关键。
- 反证：若靶机真的挂了，`get_environment` 会返回 `status=none` 或 `access_ready=false`；若地址错，报错会是 `timeout`/`refused`/`gaierror` 而非工具层中文文案。

## 坑

- **别把工具层报错当成靶机故障**：判据是「报错里有没有网络层标记」。没有 `timeout/refused/reset/EOF` ⇒ socket 从未打开 ⇒ 与靶机无关。此时重开环境、换 token、换载荷全部无效。
- **别在沙箱里反复试直连**：`Operation not permitted` 是策略拦截，不是网络抖动；重试 100 次结果一样。看到这个 errno 就该立刻放弃直连路线。
- **别把 `snippet_*.py` 的命中当成配置泄漏**：这些文件是每次 `run_python` 调用临时生成的自身脚本，内容就是刚写的代码，必然包含你搜索的关键字。判据是「文件名 + 内容是否为自己代码」。
- **别用「重试」代替归因**：同一请求重复 2 次以上会被判定为无效重复，且不产生新信息。正确做法是「失败 → 读一次平台状态取证 → 再决定是否重试」，中间必须有新的证据读取。
- **别把「没拿到 flag」写成「利用链失败」**：本次利用链（`main` 无条件 `system("/bin/sh")`）已由反汇编完全确认，失败点纯粹在投递通道。报告里必须把「已确认」与「未验证」分开写，否则下游会重排攻击面、白跑一轮。
- **`nc_ssl=true` 的题即使拿到地址也不能裸连**：必须 TLS（`ncat --ssl` / `openssl s_client`），否则会误判成「靶机没起来」。
