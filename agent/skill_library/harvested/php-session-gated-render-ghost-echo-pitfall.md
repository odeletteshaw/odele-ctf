---
id: php-session-gated-render-ghost-echo-pitfall
name: PHP 会话门控回显：固定 PHPSESSID 再测注入，别把残留 session 的幽灵回显当漏洞
description: PHP 应用回显分支由服务端 session 决定、cookie 只是数据时，如何用固定 PHPSESSID + 算术探针确认渲染分支可达，避免把残留 session 的幽灵回显误判为漏洞。
tags: [web, harvested]
stage: search
domain: [web]
phase: expert
source: harvested
imported_at: 2026-12-01
---

# PHP 会话门控回显：固定 PHPSESSID 再测注入，别把残留 session 的幽灵回显当漏洞

## 触发信号
- PHP 应用（`x-powered-by: PHP`）有登录表单，`POST` 后 `302` + `Set-Cookie: user=<输入>`，随后页面显示 `Hello <值>`。
- **同一 URL 的响应在不同轮次不一致**：有时无 cookie 也显示 `Hello admin` + Logout，有时带 `Cookie: user=admin` 反而显示登录表单。团队里多人反复"复现"却互相矛盾。
- 只发 `Cookie: user={{2*3}}` 看到的是登录表单 → 容易误判"cookie 没被渲染 / 没有 SSTI / 不是反序列化"。

## 根因
回显分支由**服务端 session**（`PHPSESSID`）决定，`user` cookie 只是被渲染的**数据**，不是登录凭据：
```php
session_start();
if (isset($_SESSION['login'])) {          // ← 真正的门
    echo $twig->createTemplate("Hello ".$_COOKIE['user'])->render();
} else { /* 登录表单 */ }
```
所以：
- 无 `PHPSESSID` → 永远走登录表单分支，`user` cookie 里的任何 payload 都不会被渲染；
- 别人（或你自己上一轮）`POST` 过之后，服务端 session 文件还在 → 无 cookie 请求也可能命中"已登录"分支，出现幽灵 `Hello admin`；
- 两个入口（如 `:80` 与 `:9999`）若 session 存储不共享，表现还会不同。

## 步骤
1. **先建立并固定一个会话**：`GET /` 拿 `Set-Cookie: PHPSESSID=...`，之后**所有**请求都显式带上这个 `PHPSESSID`，不要依赖工具自动 cookie jar（`http_request` 每次独立，不会自动回传）。
2. **走完整登录流程**：`POST /flag.php`（或登录端点）`username=x` → 记下响应里的 `Set-Cookie: user=x` 与 `PHPSESSID`。
3. **带双 cookie 复测**：`Cookie: user=<payload>; PHPSESSID=<刚拿到的>`。此时才应看到 `Hello <payload 渲染结果>`。
4. **用算术探针确认渲染**：`user={{2*3}}` → `Hello 6`。若仍是登录表单，说明 session 无效（过期/被 logout 清掉），重新 `POST` 登录再试，**不要**改 payload 或换攻击类。
5. **确认后再上利用链**（如 Twig `_self.env`、反序列化、弱比较）。

## 证据
- 无 `PHPSESSID` + `Cookie: user={{2*3}}` → 登录表单（无 `Hello`）。
- `POST /flag.php username=123` → `302` + `Set-Cookie: user=123`。
- `Cookie: user={{2*3}}; PHPSESSID=<有效会话>` → `<h2>Hello 6</h2>`，确认渲染。
- 反证：`GET /flag.php` 无任何 cookie 却出现 `Hello admin` + Logout → 是残留 session，不是"cookie 校验被绕过"。

## 坑
- **别把"幽灵回显"当成漏洞**：无 cookie 出现 `Hello admin` 是别人留下的 session，不是越权。先清空/换新 `PHPSESSID` 再判断。
- **别在 session 无效时换攻击类**：看到登录表单就转去试 SQLi / 反序列化 / 弱比较，是本类题最大的时间黑洞（本次团队因此空转多轮）。先确认"渲染分支是否可达"。
- **`logout.php` 会 `Set-Cookie: user=deleted; Max-Age=0`**，但不清 session 时页面仍可能显示已登录 —— 判断登录态要看 body 分支，不要看 cookie 是否存在。
- **两个入口不共享 session**：在 `:80` 拿的 `PHPSESSID` 拿到 `:9999` 上可能无效，换入口要重新登录。
- 工具层面：`http_request` 不维护 cookie jar，`PHPSESSID` 必须手动写进 `Cookie` 头，且与 `user` 用 `; ` 分隔。
