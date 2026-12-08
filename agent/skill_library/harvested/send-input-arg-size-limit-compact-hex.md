---
id: send-input-arg-size-limit-compact-hex
name: 投递工具参数体积上限：payload 由 run_python 生成只回传紧凑 hex，别把填充串当字面量粘贴
description: pwn 投递工具报 tool arguments were too large 时，是调用形态问题而非载荷问题：在 run_python 里构造 payload 并只回传 hex，禁止在参数中重复粘贴 padding。
tags: [pwn, harvested]
stage: search
domain: [pwn]
phase: expert
source: harvested
imported_at: 2026-12-04
---

# 投递工具参数体积上限：payload 由 run_python 生成只回传紧凑 hex，别把填充串当字面量粘贴

## 触发信号

- 投递工具（`send_input` 等）返回**工具层**报错，形如：
  `Error: tool arguments were too large (24513 chars; limit 20000; the call was not executed). Build long payloads in run_python and pass the compact result (hex/base64), not a giant literal. If you are repeating one padding/escape sequence, compute the exact short value instead — hundreds of repeats is a generation error.`
- 报错里**没有任何网络层标记**（无 timeout / refused / reset / EOF / banner 字节），且明确写着 `the call was not executed` —— 说明请求根本没发出去，靶机完全没被触碰。
- 紧接着 supervisor 提示 `same request 5× — response unchanged` / `stopped — repeated invalid tool arguments`，整轮预算被烧光。
- 典型场景：payload 只有 168 字节（hex 336 字符），但模型在工具参数里**手写/重复粘贴** `'A'*136` 的展开串，或把 payload 与命令串、多个备选 payload 一起塞进同一个参数，导致参数膨胀到 2 万字符以上。

## 步骤

1. **先判定这是「调用形态」问题，不是「载荷」问题**。判据三条同时成立：
   - 报错前缀是 `Error: tool arguments were too large`（工具层参数校验）；
   - 报错含 `the call was not executed`（未执行）；
   - 报错里给出具体字符数与上限（如 24513 / 20000）。
   此时**不要**改偏移、不要改 gadget、不要重开环境、不要怀疑 TLS —— 载荷一个字节都没发出去。
2. **把 payload 构造全部搬进 `run_python`**，只让工具参数携带「紧凑结果」：
   ```python
   import struct
   p64 = lambda x: struct.pack('<Q', x)
   payload = b'A'*136 + p64(0x4006b4) + p64(0x4006b3) + p64(0x600a90) + p64(0x4004c0)
   print(len(payload), len(payload.hex()))   # 168 336  ← 先量体积
   print(payload.hex())                      # 只把这一行复制进 send_input(hex=...)
   ```
   168 字节 → 336 hex 字符，远低于 20000 上限；**体积预算 = 字节数 × 2**，投递前先算一遍。
3. **命令串也一并拼进同一个 hex**，避免二次投递（交互式 shell 往返易超时）：
   ```python
   cmd = b'\ncat /flag /flag.txt /home/*/flag 2>/dev/null;echo DONE\n'
   print((payload + cmd).hex())   # 一次投递，末尾 echo DONE 作哨兵
   ```
4. **绝不在工具参数里出现重复填充的字面量**。`'A'*136` 必须由代码生成；若发现自己在参数里数 A 的个数，立即停手改走 run_python。
5. **一次只投一个候选 payload**。多个备选（无 ret 版 / 有 ret 版 / csu 版）分别单独调用，不要合并进一个参数；合并既撑爆上限，也让回显无法归因到具体哪条链。
6. 若确实需要超长载荷（> 10000 字节），改用「先 `read` 到 .bss 再 `system(.bss)`」的两段式链，把命令串作为第二段短投递，而不是把巨型字面量塞进参数。

## 证据

- 本次实测：`run_python` 输出 `168 336` 与完整 hex；把该 336 字符 hex 直接作为 `send_input(hex=...)` 参数 → 返回 `Input:`（正常回显，说明投递成功）。
- 反证：同一 payload 在参数里被展开/重复粘贴时，工具返回 `Error: tool arguments were too large (24513 chars; limit 20000; the call was not executed)`，连续 5 次相同报错后 supervisor 判定 `same request 5×` 并停止该节点 —— 载荷本身完全正确，纯粹是参数体积问题。
- 体积自洽：168 字节 payload + 46 字节命令 = 214 字节 → 428 hex 字符，仍远低于上限。

## 坑

- **最贵的坑：把「参数过大」误诊成「利用失败」**。报错里 `the call was not executed` 已经明说没发出去，此时改偏移/换 gadget 全是无效动作，还会把已经验证正确的链改坏。
- **别重复提交同一个超限参数**。工具对相同参数会返回相同报错，supervisor 会按「same request N×」直接终止节点；第一次报错就必须改调用形态，而不是重试。
- **别把 hex 与 text 混用**：`send_input(text=...)` 传二进制地址会因 NUL/非 UTF-8 被截断或转义膨胀；地址一律走 `hex`。
- **别在参数里写注释或说明文字**：工具参数只放 payload 本身，解释写在正文里。
- **先量体积再投递**：`print(len(payload), len(payload.hex()))` 一行成本极低，能提前拦住所有超限。
