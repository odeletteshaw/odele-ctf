---
id: placeholder-static-200-dynamic-404-cachebust-origin
name: 占位期「静态 200 / 动态 404」分叉：加查询串绕过边缘缓存回源，证明源站已死
description: 实例失效时静态文件仍 200（边缘缓存命中）而动态路由全 404，易误判「部分存活」；给静态 URL 加查询串绕过缓存回源即可证明源站已死。
tags: [web, harvested]
stage: search
domain: [web]
phase: expert
source: harvested
imported_at: 2026-12-03
---

# 占位期「静态 200 / 动态 404」分叉：加查询串绕过边缘缓存回源，证明源站已死

## 触发信号

- 已出现网关占位文案（如 `404` + `server: openresty` + 极短固定 body + `cache-control: no-store`），但**批量探测里混进了真实内容的 200**：
  - `/robots.txt` → `200`，body 是真实规则文本（如 `User-agent: *` / `Disallow: /static/xxx.txt`）；
  - `/static/xxx.txt`、`/static/css/style.css`、`/static/js/index.js` → `200`，body 是真实文件内容。
- 这些 200 的响应头与占位响应**不同源**：`cache-control: public, max-age=43200`（或 `max-age=60`）、`etag: "<epoch>.<len>-<hash>"`、`last-modified` 是**多年前**的日期、`accept-ranges: bytes`，部分还带 `x-cache: HIT`。
- 与此同时 `/`、`/index.php`、`/Secret.php`、`/flag.php` 等**动态路由全部**返回占位文案。
- 团队开始出现「实例部分存活」「静态目录里还有线索可挖」「去枚举 /static/ 下的其它文件」这类判断——本卡要拦住的就是这一步。

## 步骤

1. **先记录分叉形态**，把路径分成两组并各取一条代表：
   - 静态组：`/robots.txt`、`/static/<已知文件>`（从 robots.txt 或首页 HTML 里拿到的真实路径）；
   - 动态组：`/`、`/index.php`、`/<已知动态入口>.php`。
   记录每条的 `status / content-length / cache-control / etag / last-modified / x-cache`。
2. **做决定性实验：给静态 URL 加一个随机查询串**，强制绕过边缘缓存回源：
   ```
   GET /static/xxx.txt?cachebust=1
   GET /robots.txt?cachebust=1
   ```
   - 返回 `200` 且内容不变 → 源站活着，静态文件是真文件，继续正常侦察；
   - 返回占位文案（如 `404 Target not found`，17 字节）→ **200 全部来自边缘缓存，源站已死**。这是唯一可靠的判据。
3. **交叉验证（可选，成本低）**：对同一静态 URL 加 `Cache-Control: no-cache` 或 `Range: bytes=0-10`。若仍 200 且带 `x-cache: HIT`，说明缓存层自己就能应答，与源站无关。
4. **判定后立即停止**：静态 200 对「实例是否存活」零信息量，不要再枚举 `/static/` 下的兄弟文件（`/static/`、`/static/index.html`、`/static/js/app.js` 等）——它们要么 404 占位，要么是缓存里恰好存在的旧文件，都不构成新的攻击面。
5. **写报告时把静态 200 明确标注为「缓存残留，非活源站证据」**，并把「动态路由全部未验证」与「已排除」分开写，避免下游节点基于「静态文件能读」重排攻击面。

## 证据

- 同一时刻同一目标：`GET /` → `404`，`content-length: 17`，body `Target not found`，`cache-control: no-store`；`GET /index.php`、`GET /Secret.php`、`GET /flag.php` 同样 17 字节占位。
- 而 `GET /robots.txt` → `200`，`content-length: 46`，`cache-control: public, max-age=43200`，`etag: "1570871560.0-46-..."`，`last-modified: Sat, 12 Oct 2019 09:12:40 GMT`；`GET /static/secretkey.txt` → `200`，`content-length: 20`，同款 `etag`/`last-modified`。
- 决定性反证：`GET /static/secretkey.txt?cachebust=1` → `404 Target not found`（17 字节），`GET /robots.txt?x=1` → 同样占位。**加查询串即回源，回源即死** ⇒ 两个 200 是边缘缓存条目，不是活源站。
- 另一佐证：`/static/css/style.css` 带 `x-cache: HIT`、`last-modified: 2021-06-15`，与占位响应的 `no-store` 头完全不同源。

## 坑

- **「有 200 就是部分存活」是最贵的误判**。本次多个节点因此反复去枚举 `/static/` 下的 JS/CSS、读 CSS 找线索、把 `secretkey.txt` 当活线索继续追，消耗了整轮预算。判据永远是「加查询串后是否仍 200」，不是「有没有 200」。
- **别把 `last-modified` 当应用指纹**。缓存条目的 `last-modified` 是文件原始时间（可能是几年前），`etag` 形如 `<epoch>.<size>-<hash>` 是静态服务器生成的，两者都不能推出「后端在跑」。
- **别用「换 Host 头」来解释静态 200**。换 Host 得到的是中间盒/网关默认 vhost 页（另一张卡），与缓存命中是两回事；混在一起会把归因搞乱。
- **别在静态 200 上继续挖线索**。缓存里的 `robots.txt`、`secretkey.txt` 内容可以记录（它们确实是题目文件），但**不能据此认为对应动态入口可达**；所有依赖动态路由的假设都必须标为「未验证」。
- **`?cachebust=1` 要真的换值**。用同一个查询串重复请求可能命中缓存变体，每次换一个随机值（`?cb=<random>`）更稳。
