---
id: static-site-client-side-flag
name: 纯前端站点 flag：先抓全 JS 读源码，flag 要么硬编码、要么走 XHR 伪造提交
description: 首页是游戏/工具类纯静态页时，先把 HTML 引用的 JS/CSS 全拉下来读源码：flag 常明文硬编码在判定分支里；若只有客户端计分 + XHR 提交接口，则抠出接口伪造分数重放。
tags: [web, recon, harvested]
stage: search
domain: [web]
phase: expert
source: harvested
imported_at: 2026-11-27
---

# 纯前端站点 flag：先抓全 JS 读源码，flag 要么硬编码、要么走 XHR 伪造提交

## 触发信号
- 首页 HTML 极短（几百字节），只有 `<title>`、`<link>`、`<script src>`、`<body onload>`，正文几乎为空；页面是 Canvas 小游戏（2048/飞机大战/贪吃蛇）。
- 文案暗示「达成某条件即可获得 flag」（「得到 4096 的方块即可获得 flag 哦」「听说你是游戏高手？」）。
- 响应头是静态指纹：`etag`/`last-modified`/`accept-ranges: bytes`；两个入口（如 openresty:80 与 Apache:9999）返回**相同 ETag/Last-Modified** → 同一份静态资源，不必再找「另一个后端」。
- 关键区分有没有动态后端：响应头出现 `x-powered-by: PHP`、或 JS 里有 `xhr.open("POST", ...)` → 有后端（走伪造提交）；否则纯静态（走硬编码）。

## 步骤
1. `GET /` 读完整 HTML，列出所有 `src=`/`href=` 相对路径（`app.js`、`2048.js`、`style.css`）。
2. 逐个 `GET` 这些资源，**读全文而非只看前 200 字节**——工具输出常被截断，flag 常在文件后半段的判定函数里。
3. grep 语义锚点：`flag`、`confirm(`、`alert(`、`win`、`胜利`、`== 4096`、`xhr`、`fetch(`、`open(`、`send(`、`JSON.stringify`、`score`、`> 100000`。
4. **分叉 A：硬编码**——判定分支里直接是明文，直接读字符串：
   ```js
   if (map[i][j] == 4096) { confirm("游戏胜利\nDASCTF{...}"); }
   ```
5. **分叉 B：XHR 提交**——若 JS 里是客户端计分 + 提交接口，抠出三要素（路径 `/api.php`、方法+Content-Type、请求体字段名 `score`），判断无签名/nonce/时间戳即可伪造：
   ```
   POST /api.php
   Content-Type: application/json

   {"score": 100001}
   ```
   阈值取「条件值 +1」（`>` 而非 `>=`）。
6. 若 JS 被混淆（`_0x...`、`atob`/`decodeURIComponent`/RC4），转去按混淆还原流程静态解密，**不要**在浏览器里真玩。
7. 只有 JS 里找不到任何 flag 痕迹时，才回头枚举备份/目录（`/www.zip`、`/.git/config`、`/robots.txt`）。

## 证据
- 硬编码：首页 670B、`/2048.js` 的 `judge()` 含 `confirm("游戏胜利\nDASCTF{...}")`。
- 伪造提交：`/app_v2.js` 的 `gameover()` 分支 `gameScore > 100000` 时 `xhr.open("POST","/api.php")` + `JSON.stringify({score:gameScore})`；`POST /api.php` 带 `{"score":100001}` → `{"message":"<flag>"}`。

## 坑
- **别真玩到目标分数**：条件只是 flag 的显示/下发时机，改 JS 或直接发请求即可。
- **别只读前几百字节就下结论**：flag 常在文件尾部，必要时重新请求确认看到判定行。
- **别在纯静态站上堆注入/SSRF 载荷**：无参数/Cookie/动态路由时，`/admin`、`/api`、`/flag.php` 全 404 是预期，fuzz 纯属浪费。
- **Content-Type 要对**：后端按 JSON 解析时，表单编码 `score=100001` 会空/报错。
- **阈值边界**：`>` 用阈值+1，`>=` 用阈值本身。
- **run_python 沙箱无网络/DNS**：探 TCP 端口只能走 `http_request`，别在 Python 里 `socket` 到题域名（`gaierror`）。
- 报告 flag 前务必在**本次工具输出**里看到完整字符串（含花括号内全部字符），不要凭记忆或从上一轮摘要里抄。
