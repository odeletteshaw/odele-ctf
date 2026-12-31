---
id: web-source-leak-backdoor
name: 源码泄露定位真漏洞（pickle/JWT 后门）
description: WEB · 实战沉淀。商城/会员/后台类题卡在表面漏洞（逻辑篡改/SSTI）时，先找隐藏的源码备份链接（www.zip/.git/backup），源码里的反序列化/弱密钥后门才是正解。含 Python pickle 反序列化 RCE 的具体 payload 与 JWT 弱密钥伪造。标签:**源码泄露**、**pickle反序列化**、**JWT弱密钥**。
tags: [web, source-leak, deserialization, pickle, jwt, ctf-trick]
stage: search
domain: [web]
phase: expert
---

# 源码泄露定位真漏洞（pickle/JWT 后门）

> 实战沉淀自 ikun（CISCN2019 华北 Web2）这类「商城 + 会员/后台」题。题面给的漏洞（改价、模板注入、越权）往往不是正解，真正的后门藏在源码泄露里。

## 触发特征

- 商城/积分/会员/后台类站点；提示里有「黑科技」「后门」「flag man」「只允许 admin 访问」之类字样。
- 页面 HTML 里藏了 `www.zip`、`.git/HEAD`、`backup.zip`、`source.zip` 等**隐藏链接**（可能 `visibility:hidden` 包着）。
- 某字段（`become`/`token`/`data`/`auth`）提交后行为怪异、或提示「测试阶段只对管理员开放」。

## 第一步：源码泄露优先（比猜漏洞更值）

表面漏洞猜不出来时，**先枚举源码/备份泄露**，比在改价/SSTI 上死磕更划算：

- 页面源码里搜 `zip`、`.git`、`backup`、`href`/`src` 里非正常路径。
- 常见：`/static/xxx/www.zip`、`/.git/HEAD`、`/www.zip`、`/source.zip`、`/app.py.bak`。
- 拿到源码后直接定位**真实 sink**：反序列化、弱密钥、文件包含、SQL 拼接。

## 第二步：Python pickle 反序列化 RCE

源码里见到 `pickle.loads(...)` / `cPickle.loads(...)` / `yaml.load(...)` 直接吃用户输入，就是 RCE 点。

**构造 payload**（`__reduce__` 返回 `(callable, args)`，反序列化时执行）：

```python
import pickle, subprocess

class Evil:
    def __init__(self, fn, args): self.fn, self.args = fn, args
    def __reduce__(self): return (self.fn, self.args)

# 读 flag：eval 走 builtin，跨版本差异见下
payload = pickle.dumps(Evil(eval, ("open('/flag.txt').read()",)), protocol=2)
```

**Python 版本差异**（决定 builtin 模块名）：

- Python 2：`eval` 在 `__builtin__`，手工 pickle（协议 0，直接拼字节）：
  ```
  c__builtin__\neval\n(S"open('/flag.txt').read()"\ntR.
  ```
- Python 3：`eval` 在 `builtins`（`pickle.dumps(eval, ...)` 自动解析）。

**提交时的编码**：服务端常是 `pickle.loads(urllib.unquote(input))`，即输入被 URL 解码一次再反序列化。所以把 pickle 字节 `quote` 一次（`%80` 这种），再作为表单字段提交；`%` 会被表单层再编码一次、服务端 `unquote` 解回来。验证链路：`quote(bytes) -> 表单编码 -> 服务端 unquote -> pickle.loads`。

**判断版本**：源码里 `print '...'`（无括号）、`xrange`、`urllib.unquote`（而非 `urllib.parse.unquote`）→ Python 2。

## 第三步：JWT 弱密钥伪造（配合提权）

- 抓到 `Authorization: Bearer eyJ...` 或 `Cookie: JWT=eyJ...` → base64url 解码 header/payload 看结构。
- 用常见弱密钥（`1Kun`、`secret`、`admin`、题名小写）对签名做 HMAC-SHA256 爆破比对。
- 伪造 `{"username":"admin"}` 之类身份字段，签名后替换 Cookie 即可越权。

## 完整链路（ikun 为例）

JWT 弱密钥 `1Kun` 伪造 admin → 进 `/b1g_m4mber` → 页面隐藏 `www.zip` → 源码见 `pickle.loads(urllib.unquote(become))` → Python 2 `__builtin__.eval` pickle 读 `/flag.txt`。

## 坑

- 「改价/折扣被服务端校验拒绝」≠ 这题无解，往往只是没找到真正的后门（源码泄露/反序列化）。
- pickle 的 `subprocess.check_output` 在 Python 3 会 pickle 成 `commands.check_output`（`commands` 是 Py2 模块、Py3 无 `check_output`），跨版本不通用；用 `eval` 或 `os.popen` 更稳。
- 源码泄露可能藏在 `static_url` 之外的自定义静态目录（`/static/<随机串>/www.zip`），要从页面 `href` 里找。
