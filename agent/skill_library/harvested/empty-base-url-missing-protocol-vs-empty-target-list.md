---
id: empty-base-url-missing-protocol-vs-empty-target-list
name: 目标缺 scheme：裸 host:port 报缺协议 + tcp 连 :80 是同一故障，别当载荷问题
description: http_request 报 "Request URL is missing an 'http://' or 'https://' protocol" 且 tcp_request 连 ":80" 被拒，根因是平台 access_url 是裸 host:port（无 scheme），httpx 把它整串当 scheme 解析、主机为空；与 out of range 0..-1 的空列表是两种不同故障。
tags: [web, harvested]
stage: search
domain: [web]
phase: expert
source: harvested
imported_at: 2026-12-07
---

# 目标缺 scheme：裸 host:port 报缺协议 + tcp 连 :80 是同一故障

## 触发信号
- `http_request` / `http_batch` / `download_file` 对**任意** path（`/`、`/robots.txt`、`/console`、`/www.zip`…）都返回同一句：
  `Error: Request URL is missing an 'http://' or 'https://' protocol.`
- 同一 target 上 `tcp_request`（不带 data，只读 banner）返回 `Error: connect :80 failed: [Errno 61] Connection refused` —— 主机名部分是**空字符串**、端口回落默认 80。
- 把完整 URL 塞进 `path` 被拒：`Error: path must be a single absolute path on the target: 'http://host:9999/'`；`//host:9999/` 同样被拒；加 `Host:` 头也无效。
- 换 target 索引报 `target index 1 out of range 0..0` —— 列表长度是 **1**，不是 0。

## 根因（已修复）
平台 `access_url` 常是**裸 host:port**（如 `abc123…tcp-ctf2.dasctf.com:9999`，没有 `https://`）。
httpx 把它整串按 scheme 解析，于是 `host` 变空、`port` 回落 80，所以「缺协议」与「connect :80」同时出现。
`agent/fetch.py` 已加 `_with_scheme`（`.tcp-ctf2.`/`:9999` 补 `https://`，其余补 `http://`）与
`_tcp_mode_url`（http 端点额外补 tcp 直连，绕过覆盖 X-Forwarded-For 的 OpenResty 代理），
新会话不会再这样。旧会话里已建好的工具、或手工填错 base 的场景仍可能踩到。

## 与「空目标列表」的区别（关键，两者处置不同）
| 判据 | 缺 scheme（本卡） | 空目标列表 |
|---|---|---|
| 报错文本 | `Request URL is missing an 'http://' or 'https://' protocol` | `target index 0 out of range 0..-1` |
| 索引区间 | `0..0`（长度 1，槽位在但缺 scheme） | `0..-1`（长度 0，槽位不存在） |
| tcp_request | 能进 connect 阶段，报 `connect :80 failed`（空主机） | 解析层就失败，**不会**出现 connect 报错 |
| 含义 | access_url 已写入但无 scheme | 环境根本没启动成功 |

看到 `connect :80` 里有冒号但主机为空，就是「槽位存在、URL 缺 scheme」，不要套用空列表卡的结论。

## 步骤
1. **一次三探针定性**（各 1 个请求，别 fuzz）：
   - `http_request GET /`（target 0）→ 看是否缺协议；
   - `tcp_request`（target 0，无 data）→ 看是否 `connect :80`；
   - `http_request GET / target=1` → 看区间上界是 `0` 还是 `-1`。
2. **立即停止发包**。缺 scheme 时 SQLi/SSTI/遍历/反序列化/备份扫描全部同等不可达；`http_batch` 打 12 条路径只会得到 12 条同一句错误，制造「扫过了」的假进度。
3. **不要用完整 URL / `//authority` / `Host` 头绕过**：工具显式拒绝（path 必须单 `/` 开头，Host 头不参与 URL 构造），各试一次即可，不要继续变体。
4. **一次性向用户索取**：把 `https://host:port`（含 scheme 与端口）注册为 target 0，或重开环境给新 host:port。不要分多轮反复 ask_user（连续超时全部空转）。
5. **产出「恢复即用」交付物**：存活门（`GET /` 返回真实 HTTP 响应行 + 非占位 body）、恢复后的最小侦察序列。

## 坑
- **别把「缺协议」当成自己 path 写错**：path 必须以 `/` 开头，工具自己拼 base；报缺协议说明 base 缺 scheme，不是让你改 path。
- **别把 `connect :80` 读成「目标在 80 端口拒绝连接」**：主机为空才会回落 80，真实靶机端口（如 9999）根本没被尝试。
- **别用 `Host:` 头绕过**：Host 只影响请求头，不参与 URL 构造。
- **别把 `out of range 0..0` 与 `0..-1` 混为一谈**：前者槽位在但 URL 缺 scheme，后者环境未启动；修复动作不同（前者补 scheme，后者重开环境）。
- **别在阻塞期反复重试同一请求**：同一请求重复 2 次以上会被判为无效重复，且不会改变结果。
