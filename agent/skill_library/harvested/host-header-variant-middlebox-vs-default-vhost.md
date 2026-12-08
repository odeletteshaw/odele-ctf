---
id: host-header-variant-middlebox-vs-default-vhost
name: 占位层下换 Host 头得到不同响应：区分中间盒拦截页 / 网关默认 vhost / 真实后端
description: 占位层判定后换 Host 头会返回三种截然不同的响应，必须按 server/长度/文案归因，别把机房拦截页或网关默认 vhost 当成"真实后端复活"。
tags: [web, harvested]
stage: search
domain: [web]
phase: expert
source: harvested
imported_at: 2026-12-02
---

# 占位层下换 Host 头得到不同响应：区分中间盒拦截页 / 网关默认 vhost / 真实后端

## 触发信号
- 已判定实例未运行（`GET /` 返回固定占位文案，如 17 字节 `Target not found`，`server: openresty`，带 `cache-control: no-store` / `vary: Accept` / `x-content-type-options: nosniff`）。
- 此时若换 `Host:` 头，**响应会变**——这与「占位响应与输入无关」的直觉相反，容易误判成「后端起来了」。
- 典型三种结果同时出现：默认 Host → 占位文案；`Host: localhost` → 中文拦截页；`Host: 127.0.0.1` → 带 `Last-Modified`/`ETag` 的 nginx 404。

## 步骤
1. **先固定基线**：默认 Host 下 `GET /`，记录 `status / server / content-length / body 全文 / 全部响应头`。
2. **只换 Host 头，路径保持 `/`**，逐个试 `localhost`、`127.0.0.1`、`[::1]`、目标域名本身。每个变体记录同一组字段。
3. **按三元组 `(server, content-length, body 文案)` 归因**，而不是按状态码：
   - `server` 变了（openresty → Apache）且 body 是中文 HTML、`charset=gb2312`、标题形如「阻断提示信息」/「您访问的网站被…拦截」→ **ISP/IDC 机房安全管理系统中间盒**。它按 Host 做备案/黑名单判定，与题目无关。
   - `server` 不变但 `content-length` 变了、body 是 `<title>404 Not Found</title>…<center>nginx</center>`、且带 `Last-Modified`/`ETag`/`accept-ranges: bytes` → **网关自身的默认 vhost 静态 404 页**。`Last-Modified` 是网关镜像构建时间（如 2023 年），不是应用指纹。
   - 只有 body 出现**应用层特征**（框架错误页、`X-Powered-By`、`Set-Cookie`、业务文案、非 404 状态）才算真实后端。
4. **用「同 vhost 下的兄弟路径」交叉验证**：在 `Host: 127.0.0.1` 下再请求 `/health`、`/favicon.ico`、`/index.php`。若这些在默认 Host 下是 200、在此 vhost 下全变 404 → 该 vhost 无任何题目内容，纯网关默认站点。
5. **归因完成后停止**：三种结果都不是应用，继续换 Host 变体（大小写、加端口、`X-Forwarded-Host`）只会得到同一批中间盒/网关页。

## 证据
同一 URL `/`、同一时刻，三个 Host 变体给出三个不同的 `(server, length, status)` 三元组：
- 默认 Host：`404`，`server: openresty`，`content-length: 17`，body `Target not found`。
- `Host: localhost`：`404`，`server: Apache`，`content-length: 504`，`content-type: text/html;charset=UTF-8`，body 为 gb2312 的「阻断提示信息」页（「您访问的网站被机房安全管理系统拦截…未备案/黑名单/非法内容」）。
- `Host: 127.0.0.1`：`200`，`server: openresty`，`content-length: 138`，`last-modified: Sat, 11 Nov 2023 04:15:08 GMT`，`etag: "654effcc-8a"`，body 却是 `<title>404 Not Found</title>…<center>nginx</center>`（状态码 200 但内容是 404 页）。
- 交叉验证：`Host: 127.0.0.1` 下 `/health`、`/favicon.ico`、`/index.php`、`/flag.php` 全部 404 → 该 vhost 无题目内容。

## 坑
- **`server` 头变了不等于后端变了**：`openresty → Apache` 是中间盒插进来的，不是题目换了技术栈。看到 Apache 就去找 Apache 漏洞是方向性错误。
- **中文拦截页不是 WAF 也不是题目**：「阻断提示信息」「机房安全管理系统」「未备案」是 IDC 合规拦截，`dev:******* domain:localhost` 里的 `domain:` 字段直接暴露了它按 Host 判定。别把它当 WAF 去绕。
- **`Last-Modified` / `ETag` 不是应用指纹**：网关默认 vhost 的静态 404 页也带这两个头，日期是镜像构建时间。只有「两个入口 ETag 相同 → 同一份静态资源」这种**对比**才有意义，单看存在性无信息量。
- **状态码 200 不代表成功**：`Host: 127.0.0.1` 返回 `200` 但 body 是 nginx 404 页——网关把默认 vhost 的 404 页以 200 吐出。判据必须是 body 内容，不是状态码。
- **别把「响应变了」当成「实例复活」**：存活门只认默认 Host 下 `GET /` 的 body 不再是占位文案。Host 变体的差异在实例死亡期间**始终存在**，对存活判定零信息量。
- 与「占位响应识别」卡的分工：那张卡说「别换 Host 头试图绕过」；本卡补的是**换了之后如何正确归因**——因为实践中换 Host 确实会得到不同响应，不归因就会误判。
