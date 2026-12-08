---
id: target-resolver-empty-list-vs-placeholder
name: 目标解析层失败：target index out of range 0..-1 是空目标列表，不是占位层也不是载荷问题
description: 工具报 target index N out of range 0..-1 时目标列表长度为 0，请求从未离开工具层；须与「网关占位响应」区分，且不得记为 404 负结果。
tags: [web, harvested]
stage: search
domain: [web]
phase: expert
source: harvested
imported_at: 2026-12-03
---

# 目标解析层失败：target index out of range 0..-1 是空目标列表，不是占位层也不是载荷问题

## 触发信号
- `http_request` / `http_batch` / `tcp_request` 任一返回形如 `Error: target index 0 out of range 0..-1`（或 `target index 1 out of range 0..-1`）。
- 报错文本里**不含任何载荷层/网络层标记**：没有 `HTTP/`、没有状态码、没有 `timeout` / `refused` / `reset` / `EOF`、没有 `content-length` / `server:` 头。说明 socket 从未打开。
- 换 target 索引（0、1）、换工具（HTTP / 批量 / 裸 TCP）、换路径，全部返回**同一句**错误。
- 工作区 `os.listdir('.')` 只有自己写的脚本，无题目附件。

## 步骤
1. **先算区间，别猜**：`out of range 0..-1` 的上界是 `-1`，长度 = `(-1) - 0 + 1 = 0`。空区间 ⇒ 本会话注册目标数为 0。用一行代码自证，避免把「索引偏移」误判成「目标存在但索引错」：
   ```python
   lo, hi = 0, -1
   print("n_targets =", hi - lo + 1)   # 0
   ```
2. **做「标记缺失」判定**：把报错串丢进载荷/网络标记表里查，全不命中即证明失败发生在**目标解析层**，位于 DNS、TCP、TLS、HTTP、WAF 全部之下：
   ```python
   markers = ["HTTP/","404","timeout","refused","reset","EOF","content-length","server:"]
   err = "Error: target index 0 out of range 0..-1"
   print([m for m in markers if m.lower() in err.lower()])   # []
   ```
3. **与「占位层」严格区分**（这是最容易混淆的一步，两者处置完全不同）：

   | 判据 | 解析层失败（本卡） | 占位层（网关/平台占位服务） |
   |---|---|---|
   | 是否收到响应字节 | **0 字节** | 收到完整 HTTP 响应或 TCP banner |
   | 报错/响应形态 | 工具层 `Error: ... out of range 0..-1` | `404` + 网关默认头 + 固定短 body；或平台自述 banner |
   | 换路径是否变化 | 无响应可比 | body 逐字节相同 |
   | 处置 | 目标未注册，需用户提供 URL | 实例未运行，需用户 Start/Renew |

   关键：占位层**能收到响应**，因此可以按「响应是否随输入变化」判定；解析层失败**连判定所需的证据都不存在**，不能套用占位层的判据。
4. **立即停止发包**。此时任何 payload（SQLi / SSTI / 遍历 / 反序列化）都同等不可达，换载荷不可能改变结果。不要跑 `http_batch` 大字典——它只会返回同一条错误，制造「扫了 60 条路径」的假进度。
5. **产出「恢复即用」交付物**，而不是空转：存活门判据（`GET /` 返回真实 HTTP 响应且 body ≠ 占位文案）、恢复后的最小侦察序列、以及**预构造并本地验证过的探针集**（用 `run_python` 把 URL 编码算好、把分支表写死），目标一注册即可一次 batch 打完。
6. **一次性向用户索取**：目标 base URL（多目标按 0-based 顺序标注用途）、初始凭据/会话 cookie、题目名称或分类提示。不要分多轮反复问。

## 证据
- `http_request GET /`（省略 target）、`http_request GET / target=0`、`http_request GET / target=1`、`http_batch`（2 条）、`tcp_request target=0` —— 五种调用、三种工具入口，全部返回 `Error: target index 0 out of range 0..-1`。
- 区间计算：`hi - lo + 1 = -1 - 0 + 1 = 0`，空集。
- 标记检查：`[]`，报错串中无任何载荷/网络层标记。
- 工作区审计：`os.walk('.')` 仅见自写脚本，魔数扫描全部 `none (plain text)`，无 `PK\x03\x04` / `\x1f\x8b` / `\x89PNG` / `\x7fELF`；兄弟 run 目录为空。

## 坑
- **别把 `0..-1` 读成「索引越界，试 target=1 就好」**：上界 `-1` 表示集合为空，不是「有 1 个目标但索引从 1 开始」。试 `target=1` 只会得到 `target index 1 out of range 0..-1`，白费一轮。
- **别把它归入「占位层」卡片**：占位层的前提是收到了响应。把解析层失败写成「实例未运行」会误导用户去点 Start/Renew——而真正缺的是**目标注册**，点多少次 Start 都不会让工具里凭空出现 target。
- **别把连接层错误记为 404 负结果**：`/admin`、`/.git/HEAD`、`/www.zip` 等路径的扫描**全部无效**，不得写成「不存在」。一旦写成排除项，后续节点会基于错误前提砍掉整条攻击面。正确标注是「未验证」。
- **别在没有 token 的情况下跑 JWT 弱密钥爆破 / 构造伪造凭据**：没有捕获到 token，任何「爆破出的 secret」都是编造的，伪造凭据也无处重放——产出看起来像进展，实际零信息。
- **别把 `snippet_<hash>.py` 当题目附件**：它是 `run_python` 每次调用新建的临时脚本，文件名每轮都变，`open()` 上一轮的名字必然 `FileNotFoundError`。用 `glob.glob('snippet_*.py')` 取当前那个，或干脆不读。
- **别把解题框架自身源码里的占位符当战果**：框架模板里的示例串会污染 grep 结果，必须核对来源。
