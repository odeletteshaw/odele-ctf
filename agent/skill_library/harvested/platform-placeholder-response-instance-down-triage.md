---
id: platform-placeholder-response-instance-down-triage
name: 平台占位响应识别：网关 404 / Range Keeper banner 即实例未运行，停止发包
description: HTTP 网关统一 404 占位体 + TCP 端口 ASCII-art "TARGET NOT FOUND" banner 是平台层信号，说明容器未启动；据此停止 fuzz，改交付恢复即用的攻击面清单。
tags: [web, harvested]
stage: search
domain: [web]
phase: expert
source: harvested
imported_at: 2026-12-02
---

# 平台占位响应识别：网关 404 / Range Keeper banner 即实例未运行，停止发包

## 触发信号
- `GET /` 返回 `404`，`server: openresty`（或 nginx/envoy 等网关），`content-type: text/plain`，body 极短且是固定文案（如 `Target not found`，17 字节），并带 `cache-control: no-store`、`vary: Accept`、`x-content-type-options: nosniff` 这类**网关默认头**。
- 换任意路径（`/index.php`、`/robots.txt`、`/.git/HEAD`、`/www.zip`、`/flag`、`/admin/`）返回**逐字节相同**的 body 与 `content-length`；加 query 参数（`/?x=1`）也不变。
- 另一个高位 TCP 端口（如 9999）裸连后先吐一段 ASCII-art banner，末尾明文写着 `RANGE KEEPER [ TARGET NOT FOUND ]` / `This address has no running target.` / `Return to the challenge page, start or renew it, then reconnect.`
- 向该 TCP 端口发 `GET / HTTP/1.1\r\nHost: x\r\n\r\n` 后立刻 `EOF occurred in violation of protocol`（占位服务不解析 HTTP，直接断连）。

## 步骤
1. **先做一次双端口最小探针**（各 1 个请求，不要先 fuzz）：`http_request GET /` + `tcp_request`（不带 data，只读 banner）。
2. **按「响应是否随输入变化」判定层级**，而不是按状态码：
   - body 长度/内容对所有路径恒定 + 网关默认头 → 响应来自**网关**，不是应用；
   - banner 里出现平台自述文案（`no running target` / `start or renew`）→ 响应来自**平台占位服务**。
3. 两者同时命中 → 判定「容器实例未运行」，这是**基础设施状态，位于应用上游**。此时任何 payload 都到不了真实应用。
4. **立即停止发包**，不要换路径/换方法/换 Host/换 payload 重试（同一请求重复 2 次以上只会被判定为无效重复）。改为产出「恢复即用」的交付物：
   - 存活门（liveness gate）：`GET /` body ≠ 占位文案、`tcp_request` banner ≠ 占位文案，二者任一变化才继续；
   - 恢复后的最小侦察序列（首页全量 body → 指纹头 → 静态资源 → 备份/`.git` 泄露批量扫 → 按指纹选攻击类）；
   - 明确标注哪些结论是「未验证」而非「已排除」。
5. 需要用户动作时，一次性说明：回题目页 Start/Restart/续期，等状态 running，若地址变化请给新主机名。

## 证据
- HTTP：`GET /` → `404`，`server: openresty`，`content-length: 17`，body `Target not found`；`/index.php`、`/robots.txt`、`/.git/HEAD`、`/www.zip`、`/flag.php`、`/admin/`、`/login.php`、`/upload.php`、`/phpinfo.php`、`/backup.zip`、`/index.php.bak`、`/.index.php.swp` 共 12 条路径全部同一 17 字节 body；`/?x=1` 亦不变。
- TCP：裸连即得 ASCII-art banner，末三行为 `RANGE KEEPER [ TARGET NOT FOUND ]` / `This address has no running target.` / `Return to the challenge page, start or renew it, then reconnect.`；随后发原始 HTTP 请求 → `EOF occurred in violation of protocol`。
- 反证：真实应用通常会给差异化 404（框架错误页、`X-Powered-By`、`Set-Cookie`），且不同路径的 `content-length` 不同；本例恒定 17 字节且无任何应用层头。

## 坑
- **别把网关 404 当成「路径不存在」的负向结论**：它不排除任何路径或漏洞类，所有应用层事实都只是「未验证」。写报告时必须区分「已排除」与「未验证」，否则后续节点会基于错误前提重排攻击面。
- **别把占位 banner 当题目服务的协议指纹**：`RANGE KEEPER` 是平台文案，从中推不出真实服务的协议形态（菜单式/长度前缀/二进制）；真实 banner 必须等实例复活后重读。
- **别用「换 Host 头 / 换方法 / 加参数」试图绕过**：占位响应与输入无关，这类尝试 100% 返回同一 body，纯属浪费预算。
- **别在失效实例上跑 http_batch 大字典**：批量 fuzz 只会产生几十条相同的占位响应，掩盖真正的信号。
- **双端口形态不等于「Web + 内网服务」**：实例未运行时无法判断 80 与 9999 是否同一容器，不要据此提前锁定 SSRF/gopher 方向。
