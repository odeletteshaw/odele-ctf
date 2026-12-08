---
id: printf-percent-s-overread-leak-saved-ebp
name: 字面量格式串的 %s 越界读泄漏 saved ebp 与栈距离换算
description: printf 格式串是字面量但 %s 无 NUL 截断时，发满缓冲区长度即可越界带出 saved ebp，用返回地址前 3 字节做锚点解析，再按固定栈距离换算 buf 地址。
tags: [pwn, harvested]
stage: search
domain: [pwn]
phase: expert
source: harvested
imported_at: 2026-12-04
---

# 字面量格式串的 %s 越界读泄漏 saved ebp 与栈距离换算

## 触发信号
- 反汇编里 `printf("Hello, %s\n", buf)` 的格式串是 `.rodata` 里的**字面量**（`push <imm>` 指向 `"Hello, %s\n"`），所以**不是**格式化字符串漏洞 —— 团队据此判定「没有泄漏点」，转去找别的信息泄露。
- 但 `%s` 打印的是 `buf`，而 `buf` 只被 `memset(buf,0,0x20)` 清了 32 字节、`read(0,buf,0x30)` 允许写 48 字节：**只要第一次 read 发满 40 个非 NUL 字节，`%s` 就会越过 buf 继续打印 saved ebp 与返回地址**，直到遇到第一个 `\x00`。
- 目标无 PIE、栈地址随机（ASLR），必须拿到栈地址才能做栈迁移 / 写 ROP 参数指针。

## 步骤
1. **确认「字面量格式串 + 无 NUL 截断」这个组合**：`objdump -s -j .rodata` 看到 `Hello, %s\n`，`objdump -d` 看到 `push <该地址>` 后 `call printf@plt`。格式串是常量 ⇒ 无 `%n` 写、无 `%p` 任意读，但 `%s` 的**越界读**依然成立。
2. **算清 buf 与 saved ebp 的相对位置**：`sub esp,0x28` + `lea eax,[ebp-0x28]` ⇒ `buf = ebp-0x28`（40 字节），`buf+40` 正是 saved ebp。所以**发 40 字节非 NUL 数据**（如 `b'A'*40`）就刚好写到 saved ebp 前一个字节，`%s` 从 buf 起连续打印 40 个 A 后继续打印 saved ebp。
3. **确定截断点**：`%s` 在第一个 `\x00` 处停。返回地址（如 `0x0804862a`）小端为 `2a 86 04 08`，第 4 字节 `0x08` 非零，但**再往后**的栈内容通常很快出现 `\x00`；实测泄漏尾部停在返回地址的前 3 字节 `2a 86 04`。用这个已知的 3 字节尾巴做**对齐锚点**：`recvuntil(b'\x2a\x86\x04')`。
4. **解析泄漏**：`"Hello, "` 前缀 7 字节 + 40 字节 A = 47 字节，之后 4 字节就是 saved ebp（调用者 main 的 ebp，记作 M）：
   ```python
   d = r.recvuntil(b'\x2a\x86\x04', timeout=6)
   M = u32(d[47:51])          # 47 = len("Hello, ") + 40
   ```
   自检：`M` 应落在栈区间（`0xff...` 或 `0xffff...`），且 `M & 0xf` 常见为 0；若解出的值像 `0x41414141` 说明偏移算错。
5. **换算 buf 地址**：`call vul` 时 esp=M-8，`push ret`→M-0xc，`push ebp`→vul_ebp=M-0x10，`buf=vul_ebp-0x28=M-0x38`。**这个距离与 ASLR 无关**（同一函数调用链固定），所以只需泄漏一次 M。
6. **把 buf 地址填进后续 payload**（栈迁移的 saved ebp、ROP 的参数指针等），并回读自检。

## 证据
- `objdump -s -j .rodata`：`Hello, %s\n` 位于 `.rodata`；`objdump -d`：`push <该地址>; lea eax,[ebp-0x28]; push eax; call printf@plt` ⇒ 格式串是字面量。
- `sub esp,0x28` + `lea eax,[ebp-0x28]` ⇒ buf 40 字节，`buf+40` = saved ebp。
- 泄漏形态：`Hello, ` + 40×`A` + 4 字节栈地址 + `2a 86 04`（返回地址前 3 字节）后截断 ⇒ 用 `d[47:51]` 取 M。
- 栈距离：`esp=M-8 → push ret M-0xc → push ebp M-0x10 → buf=M-0x38`，与 gdb 观察一致。

## 坑
- **「格式串是字面量」≠「没有泄漏」**：字面量只排除了 `%n`/`%p` 类利用，`%s` 对未终止缓冲区的越界读仍然存在。别因为「不是 fmt string 漏洞」就放弃这条泄漏路径。
- **必须发满 40 个非 NUL 字节**：少发一个字节，`%s` 就会在 buf 内的 `\x00`（memset 清过）处停下，泄漏为空；发 40 个刚好把 saved ebp 顶到 `%s` 的读取路径上。
- **别用 `recv()` 一把梭**：泄漏尾部之后流里还残留返回地址的第 4 字节与 `printf` 的 `\n`（如 `\x08\n`），后续 `recv()` 会先吐这 2 字节，导致「看起来没弹 shell」的误判。用 `recvuntil(<已知 3 字节尾巴>)` 精确对齐，之后再用 `recvuntil(b'PWNED_OK')` 之类的标记对齐收割。
- **锚点要选「确定非零且唯一」的字节**：返回地址前 3 字节（如 `2a 86 04`）在无 PIE 下固定，是天然锚点；不要用 `\n` 或单字节做锚点。
- **偏移 47 别写错**：`len("Hello, ")` 是 7（含逗号与空格），不是 6；写错会整体错位 1 字节，解出的 M 看似合理实则偏移。
- **M 是调用者的 ebp，不是 buf**：直接拿 M 当 buf 用会差 0x38，栈迁移后 esp 落到错误位置，表现为「payload 发出去但没反应」。
