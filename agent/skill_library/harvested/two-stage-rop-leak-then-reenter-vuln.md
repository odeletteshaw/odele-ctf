---
id: two-stage-rop-leak-then-reenter-vuln
name: read 长度受限的两段式 ROP：段1 双泄露后回跳溢出函数换第二次输入
description: read 长度上限只够 7 个槽时，用「双泄露 + 回跳溢出函数」的 96 字节段1 换第二次输入，段2 再打 system 并接合法假返回地址
tags: [pwn, harvested]
stage: search
domain: [pwn]
phase: expert
source: harvested
imported_at: 2026-12-07
---

# read 长度受限的两段式 ROP：段1 双泄露后回跳溢出函数换第二次输入

## 触发信号
- 溢出点 `read(0, rbp-0x20, 0x64)`：缓冲区 32 字节、可写 100 字节，返回地址偏移 40 ⇒ 覆盖返回地址后**只剩 60 字节 = 7 个 8 字节槽**。
- 需要先泄露 libc 再二次利用，但一次 read 装不下「泄露 + 完整 system 链」。
- 团队把泄露链和 system 链拼在一起发，结果第二段被截断（read 只吃 100 字节），或分两次 `send_input` 导致第二次落到新连接上。

## 步骤
1. **算清槽位预算**：`(100 - 40) / 8 = 7` 槽。泄露链设计成「两个泄露 + 回跳」正好 7 槽：
   ```
   pop rdi;ret | puts@got | puts@plt | pop rdi;ret | read@got | puts@plt | vuln
   ```
   回跳 `vuln`（不是 `main`）让程序重新执行同一个 `read`，从而**在同一条连接上**获得第二次输入机会。
2. **段1 只发 96 字节**（40 填充 + 7 槽），不要多塞命令字节：多出的字节会被下一次 `read` 当成段2 的开头，导致偏移错位。
3. **解析泄露后立刻算 base 并断言**（`base1 == base2` 且 `% 0x1000 == 0`），再构造段2。
4. **段2 结构**：`40 填充 + ret 垫片 + pop rdi + binsh + system + 合法假返回地址`，共 80 字节 ≤ 100。
   - `ret` 垫片修 glibc `system` 内部 `movaps` 的 16 字节栈对齐；
   - 假返回地址填 `vuln`（或 `exit`），**不要**填 `0xdeadbeef`/`BBBB`：受监控靶机上 `system` 返回垃圾地址会 SIGSEGV，连带杀掉刚 spawn 的 shell。
5. **段2 末尾直接接命令**（同一次投递，省往返）：`payload + b'\ncat /flag; echo SENTINEL\n'`。
6. **回显判据**：出现 `/bin/sh: 1: <残留填充>: not found` 是**正常噪声**（shell 把 payload 尾部残留当命令名），真输出在其后；用 `echo SENTINEL` 确认输出收全。

## 证据
- 段1 长度自检：`len(stage1) == 96`，`stage1[40:48]` 解包等于 `pop rdi;ret`，`stage1[-8:]` 等于 `vuln`。
- 段1 回显：banner 三行 + 两行 6 字节地址（puts 遇 NUL 截断）+ 再次出现 banner ⇒ 回跳 `vuln` 成功，第二次 read 已就绪。
- 段2 长度 80，回显出现 shell 报错噪声行 → flag → 哨兵，证明 shell 真实且输出完整。

## 坑
- **回跳目标选 `vuln` 而不是 `main`**：`main` 会重跑初始化/可能重新 `setvbuf`，且偏移基准不同；直接回跳溢出函数本身最稳。
- **段1 不要带尾随换行或命令**：`read` 按字节数吃，多出的字节会污染段2 的填充区。
- **别分两次 `send_input`**：第一次返回后连接可能已关闭/重建，第二次落到新连接上就白打；一次投递两段（段1 发完等回显解析完，再发段2，仍在同一连接内）。
- **段2 超 100 字节会被截断**：若需要更长链（如 `execve` + 参数数组），改用「先 read 到 .bss 再栈迁移」，别硬塞。
- **假返回地址必须合法**：见步骤 4，这是受监控靶机上最常见的「明明拿到 shell 却立刻断」的原因。
