---
id: ret2text-stack-align-ret-gadget-abi-trace
name: ret2text 栈对齐：按 ABI 逐条推演 rsp%16，决定是否前置 ret gadget
description: 无 PIE/无 canary 的 read 溢出 ret2text 时，用 ABI「函数入口 rsp%16==8」逐条推演 main 的 leave;ret 到目标函数 call 的 rsp 模 16，静态判定是否需要前置一个 ret gadget 来避免 glibc movaps 崩溃。
tags: [pwn, harvested]
stage: search
domain: [pwn]
phase: expert
source: harvested
imported_at: 2026-12-03
---

# ret2text 栈对齐：按 ABI 逐条推演 rsp%16，决定是否前置 ret gadget

## 触发信号
- 附件是 ELF64 `ET_EXEC`（无 PIE）、无 canary、NX 开启，`main` 里 `read(0, rbp-0x20, 0x100)` 这类「读长度远大于缓冲区」的溢出，且二进制里保留了一个 `backdoor`/`win` 函数（`not stripped`，符号表直接给地址）。
- 直接 `pad + p64(win)` 跳过去后，若 win 里第一条是 `call puts@plt` / `printf` / `getenv` 等 glibc 调用，可能 SIGSEGV 在 `movaps`（`_IO_puts` 用 `movaps %xmm0,(%rsp)` 保存寄存器，要求 16 字节对齐）。
- 团队里出现「先试直接跳，崩了再加 ret」的试错循环 —— 其实可以**静态算出来**，不必靠运行时试。

## 步骤
1. **先确认偏移**：`buffer = rbp-0x20`（32 字节）+ saved rbp 8 字节 → offset to saved RIP = **40 (0x28)**。证据：`lea -0x20(%rbp),%rax` / `mov $0x100,%edx` / `call read@plt`，以及 `leave; ret` 结尾。
2. **找 ret gadget**：在 `.text` 里搜 `c3` 字节（`objdump -d` 里任意函数末尾的 `ret` 都行，如 `_init` 末尾 `0x40101a: c3`）。用文件偏移直接验证：`.text` LOAD 段 `vaddr 0x401000 → file offset 0x1000`，所以 `d[0x101a] == 0xc3`。
3. **按 ABI 逐条推演 rsp%16**（约定：函数入口处 `rsp % 16 == 8`，因为 `call` 压了 8 字节返回地址）：
   | 位置 | rsp % 16 |
   |---|---|
   | `main` 入口 | 8 |
   | `push rbp` | 0 |
   | `sub $0x20,%rsp` | 0 |
   | `leave`（`mov rbp,rsp` 后 `pop rbp`，rsp 指向 saved RIP） | 8 |
   | `ret` 弹出 RIP 后 → **进入 win** | **0** |
   | win `push rbp` | 8 |
   | win `call puts` 压入返回地址 → **puts 入口** | **0** ← ABI 要求 8，**错位 8 字节** |
4. **结论**：直接跳 win 会让 glibc 的 `movaps` 崩。payload 改为 `b'A'*40 + p64(ret) + p64(win)`：多一次 `ret` 使 win 入口 `rsp%16==8` → `push rbp` 后 0 → `call puts` 后 8，正好满足 ABI。
5. **静态核对 win 自身**：确认 win 内部 `rdi/rsi/rdx` 全由 `lea`/`mov` 自设（不依赖调用者寄存器），且函数体无 `[rbp-x]` 访问、无 `leave` → saved rbp 填任意值安全，单跳即可，不需要 ROP 链传参。
6. 若 win 是 `execve("/bin/sh", NULL, NULL)`（argv/envp 均 NULL），拿到 shell 后直接读环境变量里的 flag（`echo $FLAG` / `cat /flag*`），因为 flag 通常由运行器以环境变量注入，二进制里 `strings` 搜不到。

## 证据
- 本次实测：`e_type=0x2`（无 PIE）；`0x4011fb: f3 0f 1e fa 55`（`endbr64; push rbp`，win 入口）；`0x40101a: c3`（ret gadget）；`0x402004 = "Congratulations!!!"`、`0x402017 = "/bin/sh\0"`；二进制内 `b'flag'` 命中 0 次 → flag 只能来自运行时环境变量。
- 推演结果：直接跳 → puts 入口 `rsp%16=0`（错位）；加一个 ret → puts 入口 `rsp%16=8`（对齐）。
- 反证：若 win 内只有 `execve` 而无 glibc 调用，则对齐不敏感，直接跳也能成 —— 所以「是否需要 ret」取决于 win 里是否有 glibc 调用，先看反汇编再决定。

## 坑
- **别靠运行时试错定对齐**：`movaps` 崩溃信息在沙箱里常常拿不到（容器起不来/无 gdb），静态推演是唯一可靠路径。
- **`rsp%16` 的约定容易记反**：函数**入口**（刚被 call 后）是 8，不是 0。按「入口 8」推，`call` 前必须是 0，`call` 后变 8。
- **ret gadget 地址要落在真实 `c3` 上**：用文件偏移 `vaddr - 0x401000 + 0x1000` 直接读字节验证，别凭 objdump 截断输出猜。
- **`endbr64` 不影响**：win 首条 `f3 0f 1e fa` 是 CET 标记，跳进去正常执行，不需要跳过它。
- **saved rbp 填 `A`×8 是安全的**，前提是 win 不用 rbp 相对寻址；若 win 里有 `[rbp-x]` 访问，则必须填一个可写地址。
- **flag 不在二进制里**：`strings | grep flag` 为空是正常的，别因此判定「附件损坏」或去别处找 flag 文件；flag 由运行器注入 `FLAG` 环境变量，必须真正拿到 shell 才能读。
