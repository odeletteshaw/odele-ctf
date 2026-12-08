---
id: stripped-elf-locate-main-and-backdoor-via-immediates
name: stripped ELF 定位 main 与后门：用 _start 的 mov rdi 立即数 + system@plt 前的 mov edi 立即数
description: stripped 时用 _start 里 mov rdi 立即数定位 main，再用 call system@plt 前的 mov edi 立即数反查 .rodata 命令串，判定 ret2text 形态。
tags: [pwn, reverse, harvested]
stage: search
domain: [pwn, reverse]
phase: expert
source: harvested
imported_at: 2026-12-03
---

# stripped ELF 定位 main 与后门：用 _start 的 mov rdi 立即数 + system@plt 前的 mov edi 立即数

## 触发信号
- `file` 报 `stripped`，`nm` 输出 `no symbols`，`objdump -d` 里函数名全是 `<.text+0x...>` / `<write@plt-0x23>` 这类占位名。
- 团队开始找 `main` / `win` / `backdoor` 符号，找不到就怀疑「附件被裁过」「需要装 gdb 跑起来找」。
- 但 `.dynsym` 里能看到 `gets`/`system`/`write`/`sprintf` 等导入 —— 说明 PLT 名字还在，只是本地符号被剥了。

## 步骤
1. **先确认「剥的只是本地符号」**：`objdump -R` / `.dynsym` 仍给出 `gets@plt`、`system@plt` 等地址。这些名字是后续所有定位的锚点，别因为 `nm` 空就放弃静态分析。
2. **从 `_start` 的 `mov rdi,<imm>` 拿 main 地址**。glibc 的 `__libc_start_main` 第一个参数就是 main，`_start` 里必然有一条把 main 地址装进 `rdi` 的指令：
   ```
   40053d: 48 c7 c7 1d 06 40 00   mov rdi, 0x40061d   ← main
   400544: e8 97 ff ff ff         call 0x4004e0 <__libc_start_main@plt>
   ```
   objdump 有时把立即数打印成十进制（`mov rdi, 4195869`），换算 `hex(4195869)=0x40061d` 即可。同理 `mov rcx,<imm>` 是 `__libc_csu_fini`、`mov r8,<imm>` 是 `__libc_csu_init`。
3. **用 `--start-address/--stop-address` 定点 dump main**，别读被截断的全量输出：
   ```
   objdump -d -M intel --start-address=0x40061d --stop-address=0x4006a5 attachment.bin
   ```
4. **在 main 里找「危险输入 + 缓冲区基址」**：`lea rax,[rbp-0x40]` + `call gets@plt` → 缓冲区 64 字节，偏移 = 0x40 + 8(saved rbp) = 72。`gets` 无长度上限，NX 开着也无所谓（ret2text 不执行栈）。
5. **反查后门：找 `call system@plt` 前一条 `mov edi,<imm>`**，那个立即数就是命令串地址：
   ```
   40060d: push rbp; mov rbp,rsp
   400611: bf 34 07 40 00   mov edi, 0x400734
   400616: e8 b5 fe ff ff   call 0x4004d0 <system@plt>
   40061b: 5d               pop rbp
   40061c: c3               ret
   ```
   再用 `objdump -s -j .rodata` 看 `0x400734` 处字节：`63617420 666c6167 2e747874` = `cat flag.txt`。**这一步是判定「后门是 system(cmd) 还是 system("/bin/sh")」的唯一依据**，直接决定要不要交互式 shell。
6. **顺手确认 main 是否主动泄露后门地址**：本例 main 里 `sprintf(buf,"%p\n",0x40060d)` + `write(1,buf,9)` 会把 win 地址打印出来（`WOW:0x40060d`）。有这种「程序自己报地址」时连 PIE 泄露都省了；但**别依赖它**，无 PIE 时静态地址本来就确定。
7. **判定形态并收尾**：无 PIE + 无 canary + 后门 `system("cat flag.txt")` → `b'A'*72 + p64(0x40060d)` 一次投递即可，不需要 shell、不需要 libc 泄露、不需要 canary。

## 证据
- `nm` → `no symbols`；`file` → `stripped`；但 `objdump -R` 仍列出 `gets@plt=0x400500`、`system@plt=0x4004d0`、`write@plt=0x4004c0`、`sprintf@plt=0x400510`。
- `_start@0x400520` 内 `mov rdi, 4195869` → `0x40061d` = main（与后续 `lea rax,[rbp-0x40]`/`call gets@plt` 的函数体吻合）。
- `0x400611: mov edi, 0x400734` + `call system@plt`；`.rodata` dump `400730 01000200 63617420 666c6167 2e747874` → `0x400734` = `cat flag.txt`。
- 实测 payload `b'A'*72 + p64(0x40060d)`（80 字节）→ 远程直接回 flag，随后 core dump 属正常。

## 坑
- **别把 objdump 的十进制立即数当偏移**：`mov edi, 4196148` 是绝对地址 `0x400734`，不是 `+4196148`。
- **`stripped` ≠ 无法静态分析**：`.dynsym`/PLT 名字、`_start` 的立即数、`.rodata` 的字符串三者组合足以还原全部关键地址；不要因为 `nm` 空就转去动态调试（沙箱里常常没有 gdb）。
- **`call system@plt` 前的 `mov edi` 才是命令串**：若写成 `lea rdi,[rip+0x...]`，要自己算 `rip + 偏移`（rip = 下一条指令地址），别直接拿偏移当绝对地址。
- **后门是 `system("cat flag.txt")` 时不要追加 shell 命令**：`gets` 只吃一行，追加的 `\n` 之后字节会留在 socket 里没人读；直接单发 payload 即可，看到 flag 后进程 core dump 是预期行为，不是失败。
- **`add rsp,-128` 是 objdump 对 `sub rsp,0x80` 的另一种编码显示**，别误以为栈在增长。
