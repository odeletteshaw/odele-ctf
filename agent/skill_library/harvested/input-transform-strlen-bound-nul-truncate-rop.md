---
id: input-transform-strlen-bound-nul-truncate-rop
name: 输入变换循环按 strlen 上界会改写 ROP 链：在 saved rbp 放 NUL 截断绕过
description: 溢出后程序对缓冲区做逐字符变换（XOR/加密/大小写），且循环上界是 strlen(buf) 时，ROP 链会被改写；gets 认 NUL 而 strlen 认 NUL，在缓冲区末尾（saved rbp）放 8 个 NUL 让 strlen 提前停，变换只碰填充区。
tags: [pwn, harvested]
stage: search
domain: [pwn]
phase: expert
source: harvested
imported_at: 2026-12-04
---

# 输入变换循环按 strlen 上界改写 ROP 链：NUL 截断绕过

## 触发信号
- `gets()` 溢出点（读入不限制长度），但随后程序对缓冲区做了**逐字符变换**：XOR 加密、大小写/数字映射（如 a-z→^0x0e、A-Z→^0x0d、0-9→^0x0c）、替换表等。
- 变换循环的上界是 `strlen(buf)`（不是读入长度）。
- 现象：payload 打过去后**没崩也没生效**，回显的是变换后的乱码（如 `Ciphertext LLLL...`），ROP 链像是被「洗」掉了。

## 步骤
1. 反汇编确认读入函数：`gets()` 只认 `\n` 截断，**对 NUL 不敏感**（能在 payload 中间塞 `\x00`）；若是 `scanf("%s")` 则认空白、对 NUL 也照写，行为不同，别混。
2. 确认后续有个 `for i in 0..strlen(buf)` 的变换循环。它只改 `[0, strlen)` 范围内的字节，`strlen` 在第一个 NUL 处停。
3. **在缓冲区末尾（覆盖 saved rbp 的位置）放 NUL 字节**：`buf = 填充 + b'\x00'*8 + ROP 链`。这样 `strlen(buf)` 在填充末尾就停，变换循环只碰填充区，saved rbp 与 ROP 链原样保留。
4. 填充内容随便选（反正会被变换，输出多一行乱码不影响利用）；关键是 saved rbp 那段要覆盖成 NUL。

## 坑
- **「没崩」≠「偏移错」**：链被变换改坏、或返回地址根本没被覆盖，两种都表现为「没崩且回到菜单」。先用 cyclic/gdb 验证真实偏移，再排查变换，别急着改偏移。
- **NUL 是 gets 允许的**：很多人默认「C 字符串不能含 NUL」，但 `gets`/`read` 的读入不受 NUL 限制，只有后续的 `strlen`/字符串函数才受 NUL 限制——这正是本绕法的核心。
- **变换可能是条件性的**（只改字母/数字）：地址字节若恰好全是非字母数字（如 `0x83 0x0c 0x40`），可能恰好不被改，但这是侥幸；NUL 截断才是通用稳法。
- **先本地干跑验证偏移与 NUL 截断**：本地 glibc 与远端无关，溢出偏移、NUL 截断这些纯二进制行为本地就能确认，通了再上远端只换 libc 偏移。
