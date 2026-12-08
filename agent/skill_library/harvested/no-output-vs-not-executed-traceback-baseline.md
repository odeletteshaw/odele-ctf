---
id: no-output-vs-not-executed-traceback-baseline
name: 只回显提示符时：用 traceback 基线区分「执行成功无回显」与「未执行」
description: 服务端只回显提示符时，用「必然报错的输入能回显 traceback」建立基线，判定「无 traceback = loads 成功」；把无回显拆成「是否执行」与「如何带回结果」两个问题，优先异常回显而非带外。
tags: [misc, harvested]
stage: search
domain: [misc]
phase: expert
source: harvested
imported_at: 2026-12-08
---

# 只回显提示符时：用 traceback 基线区分「执行成功无回显」与「未执行」

## 触发信号
- 投递工具（`send_input` 等）对**任意**输入都只回显服务端提示符（如 `pickle: `），既无结果也无 traceback；团队据此判定「payload 没执行 / 服务端吞了 stdout / 需要带外回连」，开始搭监听、找 SSRF、换 gadget。
- 同时服务端源码（traceback 里可见）形如 `pickle.loads(input("pickle: ").split()[0].encode())` —— **只反序列化，不打印返回值**。
- 关键反例：同一入口下，**畸形** payload 会回显完整 traceback（`_pickle.UnpicklingError: pickle data was truncated` / `invalid load key, '8'` / `UnicodeEncodeError: surrogates not allowed`），说明 stderr 是通的、连接是活的。

## 步骤
1. **先建立「回显通道存在性」基线**，这是本卡的核心判据：
   - 发一个**必然报错**的输入（如 `hello`、`I1\n.`），确认能收到 traceback → stderr 回显通道正常；
   - 发一个**语法合法**的输入（如 `\x80\x02K\x01.`），若只回显提示符、无 traceback → `loads` 成功返回，payload 已被反序列化。
   两条合起来即可判定：**「无 traceback」= 执行成功**，而不是「没执行」。
2. **不要用「有没有输出」当成功判据**。`pickle.loads` 的返回值被丢弃，`os.system` 的 stdout 继承服务端进程、不回到 socket —— 这两点叠加导致「成功」与「什么都没发生」在客户端看起来完全一样。
3. **把「无回显」拆成两个独立问题分别解决**：
   - 问题 A：payload 是否被执行 → 用步骤 1 的 traceback 基线判定，**不要**靠输出。
   - 问题 B：如何把结果带回来 → 换 gadget，而不是换通道：
     - `builtins.eval` + `print(...)`：`print` 写的是服务端进程的 stdout，若服务端 stdout 就是 socket（`/app/run` 直接跑在 nc 下）则能回显；
     - 把结果塞进**异常消息**：`builtins.eval` 传 `1/0` 之类，或 `raise Exception(open("/flag").read())`，异常 traceback 走 stderr，而 stderr 已被步骤 1 证明可达；
     - 最后才考虑带外（DNS/HTTP 回连），前提是沙箱有出网能力 —— 先验证，别默认。
4. **用「副作用可观测」的探针代替盲猜**：先投一个会改变可观测状态的 payload（如 `builtins.eval` 传 `print("MARK")`），若仍无输出，再投一个**故意抛异常**的（`builtins.eval` 传 `1/0`）：
   - 出现 `ZeroDivisionError` traceback → eval 确实执行了，问题只在 stdout 不回传 → 走异常回显；
   - 仍是裸提示符 → payload 没被执行，回到 payload 形态排查（见另一张卡：无空白 opcode 流）。
5. **异常回显的构造要点**：异常消息里不能含空白字节（若入口有 `split()` 约束），用 `open("/flag").read()` 这类无空格表达式；`eval` 只能求值表达式，`raise` 语句要用 `exec` 或 `__import__("builtins").exec`。

## 证据
- 基线对照（同一入口、同一连接方式）：
  - `send_input(text="hello")` → `pickle: ` + `_pickle.UnpicklingError: Memo value not found at index 101`（stderr 可达）；
  - `send_input(text="I1\n.")` → `pickle: ` + `_pickle.UnpicklingError: pickle data was truncated`（stderr 可达）；
  - `send_input(hex="80024b012e")`（合法 protocol 2 整数）→ 仅 `pickle: `，**无 traceback** → `loads` 成功返回。
- 手工构造的无空白 `builtins.eval` payload（70 字节，本地 `pickle.loads` 实测返回 `##\n# Host Database #\n`）投远程 → 仅 `pickle: `，无 traceback → 反序列化成功，但 `print` 的输出未回到 socket。
- 反证：若 payload 形态错误（hex 文本、base64、protocol 0），回显**一定**带 traceback；「裸提示符」只出现在语法合法的 payload 上。

## 坑
- **别把「裸提示符」当失败**：这是 `loads` 成功 + 返回值被丢弃的**预期**结果。据此去改偏移/换 gadget/搭带外通道，会把已经成功的反序列化改坏。
- **别把「无回显」升级成架构结论**（「服务端吞了 stdout」「必须 SSRF」）：先用必然报错的输入证明 stderr 通道存在，再谈通道问题。
- **`os.system` 天生无回显**：它的 stdout 是服务端进程的 fd 1，不是 socket；要回显必须让**服务端进程自己**写 socket（`print`/`sys.stdout.write`）或走 stderr（异常）。
- **`UnicodeEncodeError: surrogates not allowed` 是投递层问题**：说明工具把二进制字节按 UTF-8 解码再编码，`\x80` 变成了孤立代理字符；改用 `send_input(hex=...)` 投原始字节，别用 text。
- **别在无回显时反复重发同一 payload**：supervisor 会报 `same request N× — response unchanged` 并停轮；每次重发必须改变一个变量（gadget / 回显方式 / 探针）。
