---
id: scanf-signed-length-check-negative-bypass-staged-send
name: scanf 读长度 + 有符号 jle 校验：负数绕过使 read 巨读，须分包投递
description: 程序先 scanf("%d") 读长度再用有符号 jle 校验、随后把该长度当 read 的 count：输入负数既过校验又零扩展成巨读；配合 stdio readahead 必须分包发送。
tags: [pwn, harvested]
stage: search
domain: [pwn]
phase: expert
source: harvested
imported_at: 2026-12-07
---

# scanf 读长度 + 有符号 jle 校验：负数绕过使 read 巨读，须分包投递

## 触发信号
- 反汇编里先 `call __isoc99_scanf@plt`（格式串 `"%d"`，目标 `lea rax,[rbp-4]`），紧接着 `mov eax,[rbp-4]` / `cmp eax,0xa` / `jle <继续>`，超限分支打印 "too long" 后 `exit(-1)`。
- 放行分支里 `mov edx,[rbp-4]`（**32 位写**）作为 `read` 的 count，`lea rax,[rbp-0x10]` 作为缓冲区 → 缓冲区只有 16 字节。
- 团队按「长度必须 ≤10 才能过校验，所以溢出不可能」推进，或反复试 11/16/0x100 都被 "too long" 挡回，误判「无溢出」。
- 另一类失败形态：payload 一次全发，程序停在 `[+]What's u name?` 后无任何反应/超时，团队归因「偏移错」。

## 步骤
1. **判比较是否有符号**：`jle`(7e) / `jl`(7c) / `jg`(7f) 是有符号；`jbe`(76) / `ja`(77) 才是无符号。有符号比较下**负数全部放行**（-1 ≤ 10 成立）。这是整条链的入口。
2. **判 count 的位宽**：`mov edx,[rbp-4]` 是 32 位写，x86-64 下写 32 位寄存器会**零扩展**到 64 位 → `-1` 变成 `0xFFFFFFFF`（约 4 GiB）。若写成 `movsxd rdx,[rbp-4]` 则是符号扩展，负数会变成巨大值同样可用；若 `mov rdx,[rbp-4]` 读 8 字节则要另算。**必须看指令后缀/寄存器名，别假设**。
3. **算偏移**：`buf = rbp-0x10` → 覆盖返回地址需 `0x10 + 8(saved rbp) = 24` 字节填充。用 `lea` 的立即数直接算，别套「缓冲区大小 + 8」的模糊记忆。
4. **分包投递（本卡最关键的坑）**：`scanf("%d")` 走 stdio，会**预读**一大块进 FILE 缓冲区。若把 `-1\n` 和 payload 一次发出，payload 会被 scanf 的 readahead 吞进用户态缓冲区，后面的裸 `read(0,...)` 永远等不到数据 → 表现为「卡在 What's u name? 无反应」。
   - 正确时序：先发 `-1\n`（或 `-1`），**等回显出现 `What's u name?`**（或 sleep 0.5–1s），再发 payload。
   - payload **不要带尾随换行**：`read` 会把它一起写进栈，污染返回地址之后的链。
5. **payload 结构**：`b'A'*24 + p64(ret_gadget) + p64(win)`。win 内部若 `call system@plt`，必须前置一个裸 `ret` 做 16 字节对齐（否则 glibc `movaps` 崩，远程表现为 EOF / `dumped core`）。裸 `ret` 可从 `_init` 尾部取（`48 83 c4 08 c3` 的 `c3`），用文件偏移直接验字节：`data[0x599] == 0xc3`。
6. **第三条消息才是命令**：shell 起来后再发 `echo PWNED_OK; cat /flag*`。用 `echo PWNED_OK` 作 shell 存活 oracle，命中即证明 shell 真实。
7. **自检**：`len(payload)==40`、`payload[24:32]` 解包等于 ret gadget、`payload[32:40]` 等于 win；`b'\n' not in payload`。

## 证据
- 反汇编：`4007dd: call __isoc99_scanf@plt`；`4007e2: mov eax,[rbp-4]` / `4007e5: cmp eax,0xa` / `4007e8: 7e 14 jle 4007fe`；`400808: mov edx,[rbp-4]`；`40080b: lea rax,[rbp-0x10]`；`400726 <backdoor>: mov edi,0x4008b8("/bin/sh"); call system@plt`。
- 字节自检：`data[0x893:0x895] == 5fc3`（pop rdi;ret）、`data[0x599] == c3`（裸 ret）、`data[0x8b8:0x8c0] == b'/bin/sh\x00'`。
- 远程实测：先发 `-1\n` → 回显到 `[+]What's u name?`；再发 40 字节 payload → 无崩溃；再发 `echo PWNED_OK; cat /flag*` → 回显 `PWNED_OK` + flag。
- 反证：把 `-1\n` 与 payload 合并一次发送 → 停在 `What's u name?` 无后续（readahead 吞掉 payload）；不加裸 ret 直接跳 win → `dumped core` / EOF。

## 坑
- **别把「长度校验存在」当成「无溢出」**：先看 `jle` 还是 `jbe`，有符号比较就是绕过点。
- **别用正数硬撞校验**：`0x100`、`0x7fffffff` 都 >10 被拒；只有负数能同时满足「过校验」和「count 巨大」。
- **别一次发完**：stdio readahead 是本题两轮实战都复现的失败原因，分包 + 等提示符是硬要求。
- **payload 别带尾随 `\n`**：`read` 不像 `gets` 会在换行处停，换行会写进栈。
- **别省对齐 ret**：Ubuntu 16 / glibc 2.23 同样在 `movaps` 上崩，不能因为「老 glibc 应该没事」跳过。
