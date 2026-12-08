---
id: gated-page-snippet-truncation-read-full-body
name: 门控题批量探测被 snippet 截断：报错文案在 <style> 之后，必须用 identity 读全量 body
description: 逐层请求头门控题里，http_batch 的 snippet 只给前 ~300 字符，而报错文案常在内联 <style> 之后（400+ 字节处），导致所有变体看起来逐字节相同、误判「门控没被突破」；用 Accept-Encoding: identity 读全量 body 才能看到每层文案变化。
tags: [web, harvested]
stage: search
domain: [web]
phase: expert
source: harvested
imported_at: 2026-12-03
---

# 门控题批量探测被 snippet 截断：报错文案在 <style> 之后，必须用 identity 读全量 body

## 触发信号

- 目标页面是「逐层请求头门控」型（Referer → User-Agent → 来源 IP），每层失败返回**同一张 HTML 模板**，只有 `<h1>` 文案不同。
- 响应头带 `content-encoding: gzip` + `transfer-encoding: chunked`，**没有 `content-length`**。
- 用 `http_batch` 一次打十几个头变体，返回的每条 snippet 都是同一段开头（`<!DOCTYPE html> <html> <style> .slickButton3 {...`），看起来**逐字节相同**。
- 于是得出错误结论：「三头齐发也没改变响应 → 门控没被突破 → 必须 SSRF / 校验 REMOTE_ADDR」。本次执行就是这样连续误判了 6 个节点。

## 步骤

1. **先量出报错文案在 body 里的偏移**，别假设它在开头。这类页面把一大段内联 `<style>` 放在 `<h1>` 之前：
   ```python
   style = """<!DOCTYPE html>\n<html>\n<style>\n.slickButton3 { margin-right:20px; ... }\n</style>"""
   print(len(style))   # ~406 —— <h1> 在 400 字节之后
   ```
2. **算 snippet 覆盖率**：snippet 约 300 字符，body 约 2380 字节 → 只看到 **12.6%**，且截断点落在 `<style>` 内部，**永远读不到 `<h1>`**。
3. **改用 `Accept-Encoding: identity` 单发**，强制服务端不压缩、返回 `content-length`，body 完整可读：
   ```
   GET /Secret.php
   Accept-Encoding: identity
   ```
   响应头从 `content-encoding: gzip` + `transfer-encoding: chunked` 变成 `content-length: 2397`，body 全文可见。
4. **用 `content-length` 当门控 oracle**（比读文案更快）：每加一个头，`content-length` 会变（本次实测 2397 → 2377 → 2387），**长度变化即证明该层已通过**。长度不变 = 该头无效。
5. 逐层推进，每层只加一个头，记录 `(请求头集合, content-length, <h1> 文案)` 三元组。

## 证据

- 无头 + identity：`content-length: 2397`，`<h1>` = `It doesn't come from 'https://...'`（第 1 层）。
- 加正确 Referer：`content-length: 2377`，`<h1>` = `Please use "Syclover" browser`（第 2 层）→ **长度变了，证明第 1 层通过**。
- 再加 `User-Agent: Syclover`：`content-length: 2387`，`<h1>` = `No!!! you can only read this locally!!!`（第 3 层）。
- 反证：同一批请求走 gzip 时，三条 snippet 开头完全一致，肉眼无法区分——这就是误判来源。

## 坑

- **`http_batch` 的 snippet 是「前 N 字符」，不是「关键字段」**。对模板化页面（大段 CSS 在前、结论在后），snippet 的信息量接近 0。凡是「多个变体响应看起来一样」的场合，先怀疑截断，再怀疑载荷。
- **gzip + chunked 时没有 `content-length`**，连「长度变化」这个廉价 oracle 都拿不到；`Accept-Encoding: identity` 一举解决「读不到文案」和「没有长度可比」两个问题。
- **别把「响应看起来没变」升级成架构结论**。本次由截断直接推出「校验读真实 REMOTE_ADDR、必须 SSRF」，把整条解题链带偏。响应未变只说明**你没看到变化**，不说明服务端没变化。
- 门控题的每一层文案是**唯一可靠信号**，务必逐层读全量 body 确认，不要靠 snippet 或记忆推断当前停在第几层。
- 一旦拿到 `content-length` 作为 oracle，就不要再靠肉眼比对 HTML 了——数字比字符串可靠。
