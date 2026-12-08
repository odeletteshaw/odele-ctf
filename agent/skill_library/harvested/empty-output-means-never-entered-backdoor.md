---
id: empty-output-means-never-entered-backdoor
name: 后门必然打印却全程空回显：先静态排除「没进后门」，别归因投递抖动
description: 后门用 putchar/puts 逐字节打印时，进入即必有输出；全程 [no output] 说明崩溃在进入前（偏移错），不是投递抖动或 TLS 问题。
tags: [pwn, harvested]
stage: search
domain: [pwn]
phase: expert
source: harvested
imported_at: 2026-12-03
---

# 后门必然打印却全程空回显：先静态排除「没进后门」，别归因投递抖动

## 触发信号

- 32 位无 PIE 静态 ELF，`main` 是 `sub esp,N` + `lea eax,[esp+4]` + `call gets` 的无帧指针形态，后门（`get_flag`/`win`）内部是 `fopen` → `getc` 循环 → `putchar` 逐字节打印 → `fclose` → `ret`。
- 按算出的 payload 投递，`send_input` **每一次都返回 `[no output]`**（空），连普通 `hello` 输入也无回显。
- 团队开始把空输出归因为「投递侧抖动」「`nc_ssl=true` 需要 TLS」「靶机挂了」「环境没绑定」，于是反复重发同一 payload、换换行、换工具，甚至去重开环境。
- 关键反证被忽略：**后门一旦被进入，输出是必然的**（`putchar` 每字节一次，哪怕只读到 1 字节也会打印），所以「零输出」与「后门已执行」在逻辑上互斥。

## 步骤

1. **先给后门做「输出必然性」判定**，这是分诊的前提。读后门函数体，确认它是否无条件打印：
   ```
   call fopen ; mov esi,eax
   loop: mov [esp],esi ; call getc ; ... ; mov [esp],ecx ; call putchar ; jne loop
   call fclose ; ret
   ```
   只要存在 `putchar`/`puts`/`write` 在成功路径上，就成立「进入 ⇒ 有输出」。
2. **据此把「空输出」的两种成因分开**，不要混为一谈：
   - (a) **从未进入后门** —— 返回地址槽没被覆盖成后门地址（偏移错），崩溃发生在 `main` 的 `ret` 处；
   - (b) **进入了但 `fopen` 失败** —— 路径是相对路径（如 `flag.txt`），cwd 不对时 `fopen` 返回 NULL，`getc(NULL)` 崩溃，同样零输出。
   两者远程表现**完全一致**，所以必须先用静态手段排除 (a)，否则会一直在 (b) 上瞎猜。
3. **用「槽位回读」静态排除 (a)**，把偏移算错 4 字节这类错误当场抓出来：
   ```python
   import struct
   p32=lambda x: struct.pack('<I',x)
   OFF, WIN = 56, 0x080489a0
   pl = b'A'*OFF + p32(WIN) + p32(0x0804e6a0) + p32(0x308cd64f) + p32(0x195719d1)
   assert struct.unpack('<I', pl[OFF:OFF+4])[0] == WIN   # 返回地址槽确实是后门
   ```
   再**反向验证错误偏移会怎样**：若用 `OFF=60`，则真正的返回地址槽（索引 56）里是 `b'AAAA'` = `0x41414141`，`main` 的 `ret` 直接跳到野地址 → 崩溃在进入后门之前 → 必然零输出。这一步能把「偏移错」与「投递问题」彻底区分开。
4. **偏移公式必须按本二进制的 `sub esp` 值算，不能套模板**：`sub esp,N` + `lea eax,[esp+4]` ⇒ 偏移 = `N − 4`。注意 `N=0x3c` 与 `N=60` 是同一个数，都得到 56；把「缓冲区 60 字节」当成偏移（60）就多算 4 字节。**自检恒等式**：`payload[OFF:OFF+4]` 解包 == 后门地址，且 `payload[OFF-4:OFF]` 全是填充字节。
5. **排除 (a) 后再查 (b)**：用段映射读出 `fopen` 的路径字符串，确认是相对路径还是绝对路径；相对路径时远程 cwd 未知，属于「可能失败」而非「一定失败」，此时才值得考虑换绝对路径或改用 ROP 调 `open`。
6. **只有在 (a)(b) 都被静态排除后**，才允许怀疑投递层（TLS / 环境未绑定 / 抖动）。顺序反了就会把「偏移错 4 字节」误诊成基础设施故障，白白消耗整轮预算。

## 证据

- 后门反汇编（`objdump -d --start-address=... --stop-address=...`）：`call fopen` → `mov esi,eax` → 循环内 `call getc` / `call putchar` → `call fclose` → `ret`，成功路径上必然产生输出。
- 偏移自检：`OFF=56` 时 `pl[56:60] == a0890408`（后门地址）；`OFF=60` 时 `pl[56:60] == 41414141`（`0x41414141`，野地址）→ 崩溃在 `main` 的 `ret`，后门从未执行。
- 同一二进制里 `sub esp,60` 与 `sub esp,0x3c` 数值相同，均得偏移 56；把「缓冲区 60 字节」当偏移是本次多算 4 字节的直接原因。
- 反证：若真是投递层故障，则**任何**输入（包括 `hello`）都无回显且无连接错误；但此时静态自检已能证明 payload 的返回地址槽是野地址，故「投递故障」假设被排除。

## 坑

- **别把「后门会打印」和「shell 静默」混为一谈**：`system("/bin/sh")` 成功后零输出是**预期**；而 `putchar` 型后门零输出是**异常**。判据取决于后门函数体，不取决于「ret2text 通常无回显」的经验。
- **别用「重发同一 payload」当诊断**：同一 payload 重发 N 次结果必然相同（确定性崩溃），重发不产生新信息，只会被判定为无效重复。
- **别先怀疑 TLS / 环境未绑定**：这两者会给出**工具层报错**或连接层异常；`[no output]` 是「连接成功但无数据」，属于应用层现象，归因必须落在 payload 上。
- **别把「缓冲区大小」当「偏移」**：`sub esp,N` 里 `N` 是帧大小，缓冲区起点在 `esp+4`，偏移是 `N−4`；多算 4 字节的表现恰好就是「地址看着对、一投就崩、且零输出」。
- **别忽略后门返回地址槽**：即使偏移正确，返回地址槽填 `main` 会让程序重新执行 `main` 再 `gets` 一次（挂住等输入，表现为无输出），填无效地址则崩溃且 stdout 未 flush；应填 `exit` 让进程正常退出并刷新缓冲。
