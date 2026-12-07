---
id: empty-base-url-missing-protocol-vs-empty-target-list
name: 目标 base URL 为空：缺协议报错 + tcp 连 :80 是同一故障，别当载荷问题
description: http_request 报 "Request URL is missing an 'http://' or 'https://' protocol" 且 tcp_request 连 ":80" 被拒，说明 target 0 的 base URL 是空字符串（与 out of range 0..-1 的空列表是两种不同故障），任何路径/payload 都不可达。
tags: [web, harvested]
source: harvested
imported_at: 2026-12-07
---

# 目标 base URL 为空：缺协议报错 + tcp 连 :80 是同一故障，别当载荷问题

## 触发信号
- `http_request` / `http_batch` / `download_file` 对**任意** path（`/`、`/robots.txt`、`/console`、`/www.zip`…）都返回同一句：
  `Error: Request URL is missing an 'http://' or 'https://' protocol.`
- 同一 target 上 `tcp_request`（不带 data，只读 banner）返回 `Error: connect :80 failed: [Errno 61] Connection refused` —— 主机名部分是**空字符串**、端口回落默认 80。
- 把完整 URL 塞进 `path` 被拒：`Error: path must be a single absolute path on the target: 'http://host:9999/'`；协议相对形式 `//host:9999/` 同样被拒；加 `Host:` 头也无效（Host 头不参与 base URL 拼接）。
- 换 target 索引报 `target index 1 out of range 0..0` —— 列表长度是 **1**，不是 0。

## 与「空目标列表」的区别（关键，两者处置不同）
| 判据 | base URL 为空（本卡） | 空目标列表（out of range 0..-1） |
|---|---|---|
| 报错文本 | `Request URL is missing an 'http://' or 'https://' protocol` | `target index 0 out of range 0..-1` |
| 索引区间 | `0..0`（长度 1，槽位存在但内容为空） | `0..-1`（长度 0，槽位不存在） |
| tcp_request | 能进入 connect 阶段，报 `connect :80 failed`（空主机） | 在解析层就失败，**不会**出现 connect 报错 |
| 含义 | 环境已分配但 access_url 未写入/为空串 | 环境根本没启动成功 |

看到 `connect :80` 里有冒号但主机为空，就是「槽位存在、URL 为空」，不要套用空列表卡的结论。

## 步骤
1. **一次三探针定性**（各 1 个请求，别 fuzz）：
   - `http_request GET /`（target 0）→ 看是否缺协议；
   - `tcp_request`（target 0，无 data）→ 看是否 `connect :80`；
   - `http_request GET / target=1` → 看区间上界是 `0` 还是 `-1`。
2. **确认不可绕过**：完整 URL / `//authority` / `Host` 头三种写法各试一次即可（工具显式拒绝），不要继续变体。
3. **立即停止发包**。base URL 为空时，SQLi/SSTI/遍历/反序列化/备份扫描全部同等不可达；`http_batch` 打 12 条路径只会得到 12 条同一句错误，制造「扫过了」的假进度。
4. **不要在工作区里找靶机地址**：`run_python` 的 cwd 只有自己写的 `snippet_*.py`；全仓库正则扫 `*.ctf2.dasctf.com` 只会命中历史 notes 里的**旧题**地址，把它当本题靶机是错误归因。
5. **产出「恢复即用」交付物**：存活门（`GET /` 返回真实 HTTP 响应行 + 非占位 body）、恢复后的最小侦察序列、以及本地用 `run_python` 预编码好的探针集，目标一注册即可一次 batch 打完。
6. **一次性向用户索取**：把 `http://host:port`（含 scheme 与端口）注册为 target 0，或重开环境给新 host:port。不要分多轮反复 ask_user（本次连续 3 次超时，全部空转）。

## 证据
- `http_request GET /`、`http_batch`（12 条路径）、`download_file /` 全部返回 `Request URL is missing an 'http://' or 'https://' protocol.`，无一条产生 HTTP 响应行。
- `tcp_request target=0` → `connect :80 failed: [Errno 61] Connection refused`；`target=1/2` → `out of range 0..0`（长度 1）。
- `path='http://host:9999/'` 与 `path='//host:9999/'` 均被 `path must be a single absolute path on the target` 拒绝。
- 工作区 `os.listdir('.')` 仅 `snippet_*.py`；仓库内唯一 ctf2 域名命中来自旧题 notes，与本题无关。

## 坑
- **别把「缺协议」当成自己 path 写错**：path 必须以 `/` 开头，工具自己拼 base；报缺协议说明 base 为空，不是让你补 scheme。
- **别把 `connect :80` 读成「目标在 80 端口拒绝连接」**：主机为空才会回落 80，真实靶机端口（如 9999）根本没被尝试。
- **别用 `Host:` 头绕过**：Host 只影响请求头，不参与 URL 构造。
- **别把 `out of range 0..0` 与 `0..-1` 混为一谈**：前者说明槽位存在但 URL 空，后者说明环境未启动；修复动作不同（前者补 URL，后者重开环境）。
- **别在阻塞期反复重试同一请求**：同一请求重复 2 次以上会被判为无效重复，且不会改变结果。
