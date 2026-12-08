---
id: placeholder-200-exceptions-health-favicon
name: 占位响应里的 200 例外：/health 与 /favicon.ico 属网关自身，别当实例复活
description: 实例未运行时网关占位层并非所有路径都 404：/health 返回 200 ok、/favicon.ico 返回真实 PNG，二者是网关自身端点，不能作为存活判据。
tags: [web, harvested]
stage: search
domain: [web]
phase: expert
source: harvested
imported_at: 2026-12-02
---

# 占位响应里的 200 例外：/health 与 /favicon.ico 属网关自身，别当实例复活

## 触发信号
- 已判定「实例未运行」：`GET /` 返回极短固定文案（如 17 字节 `Target not found`），`server: openresty`，带 `cache-control: no-store` / `vary: Accept` / `x-content-type-options: nosniff`；高位 TCP 端口吐 `RANGE KEEPER [ TARGET NOT FOUND ]` banner。
- 但批量探测时**混进了 200**：`/health` → `200` body 恰为 `ok`；`/favicon.ico` → `200`，`content-type: image/vnd.microsoft.icon`，`content-length` 数千字节，且带 `cache-control: public, max-age=2592000` 与 `x-readtime: 1`。
- 这类 200 会让人误判「实例复活了 / 有应用层响应可分析」，从而把预算投到不存在的攻击面上。

## 步骤
1. **先建立占位基线**：`GET /` 记录 status、`content-length`、body 全文、全部响应头。这是后续所有判定的参照物。
2. **批量探测时把 200 单独拎出来看，而不是只看「有没有非 404」**。对每个 200 逐项核对：
   - body 是否就是占位文案的变体（`ok`、`healthy`、空串）→ 网关健康检查；
   - `content-type` 是否为静态资源类型（`image/*`、`text/css`、`font/*`）→ 网关自带静态资产；
   - 响应头是否与占位响应**不同源**：占位层是 `cache-control: no-store`，而静态资产是 `cache-control: public, max-age=...` + `x-readtime`（CDN/静态处理器特征）。头不一致即说明不是同一个 handler。
3. **用「同族路径」做对照实验**：`/health` 200 时再试 `/healthz`、`/health/`、`/status`、`/ping`。若只有 `/health` 命中而兄弟路径全回占位文案 → 是网关写死的单点，不是应用路由（真实应用的健康检查通常成族出现，且会带应用指纹头）。
4. **对 200 的二进制资产做结构体检再决定是否深挖**：`download_file` 落盘原始字节 → `run_python` 读魔数、遍历容器 chunk、提取可打印串。
   - PNG：`89504e47`，chunk 序列 `IHDR → sRGB → IDAT → IEND`，无 `tEXt`/`iTXt`/`zTXt`，`IEND` 后无 trailing 字节；
   - 解 RGBA 后看 RGB LSB 与 alpha LSB 是否全 0、alpha 是否有大量渐变值（数百个不同 alpha = 抗锯齿图标，不是隐写）。
   - 结论为「平台通用图标」时，明确写进报告：**不是题目附件，不构成 Misc/Reverse 线索**。
5. **存活门只认占位基线本身**：判据是 `GET /` 的 body ≠ 占位文案（或 `content-length` ≠ 基线值），**不是**「出现了任何 200」。`/health` 与 `/favicon.ico` 的 200 在实例死亡期间**始终存在**，对存活判定零信息量。

## 证据
- 同一时刻同一目标：`GET /` → `404`，`content-length: 17`，body `Target not found`；`GET /healthz` → `404` 占位；`GET /robots.txt` → `404` 占位；而 `GET /health` → `200` body `ok`，`GET /favicon.ico` → `200` 真实 PNG。
- favicon 结构体检：6463 字节，魔数 `89504e470d0a1a0a`，chunk 仅 `IHDR(13) / sRGB(1) / IDAT(6393) / IEND(0)`，无文本 chunk，`IEND` 后无 trailing；解码为 202×202 RGBA，RGB LSB 全 0，alpha 有 230 个不同值（抗锯齿），可打印串仅为 IDAT 压缩流噪声。
- 头部分源：占位响应 `cache-control: no-store`；favicon `cache-control: public, max-age=2592000, no-cache` + `x-readtime: 1` → 不同 handler。
- 反证：实例死亡期间多次复检，`/health` 与 `/favicon.ico` 的 200 恒定不变，与 `GET /` 的占位文案同时存在 → 二者不随实例状态变化。

## 坑
- **别把「有 200」当成「实例活了」**：这是本类题最容易犯的误判。存活门必须锚定占位基线（body 内容/长度），而不是状态码分布。
- **别把网关 favicon 当题目附件去逆向**：它带 `x-readtime` 与长 `max-age`，是 CDN 静态处理器发的平台图标；对它做 LSB/隐写/字符串分析是纯空转，且容易把压缩流噪声误读成「可疑字符串」。
- **别把 `/health` 的 `ok` 当应用指纹**：`ok` 无版本、无框架信息，推不出任何技术栈；真实应用的健康检查通常返回 JSON 且带 `X-Powered-By`/`Set-Cookie`。
- **别因为 200 例外就重启整轮侦察**：例外是网关固有行为，不改变「实例未运行」的结论；继续发包仍是空转。
- **报告里要区分「网关自身端点」与「应用端点」**：把 `/health`、`/favicon.ico` 明确标注为网关资产，避免后续节点把它们当攻击面重排计划。
