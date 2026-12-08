---
id: static-payload-slot-selfcheck-no-local-run
name: 本地跑不了 i386 ELF 时：用槽位回读自检表静态钉死 payload，再一次性投远程
description: 沙箱无法执行 i386 ELF 时，用「槽位回读自检表 + 段映射翻译立即数」替代动态验证，把 payload 静态钉死后一次投远程，并按返回形态归因失败。
tags: [pwn, harvested]
stage: search
domain: [pwn]
phase: expert
source: harvested
imported_at: 2026-12-03
---

# 本地跑不了 i386 ELF 时：用槽位回读自检表静态钉死 payload，再一次性投远程

## 触发信号
- 32 位静态链接 ELF（`not stripped`），`nm` 能给出 `main` / 后门 / `exit` 地址，但沙箱是 macOS/arm64，`run_binary` 跑不起来（`Exec format error`），没有 qemu/docker。
- 团队按「先本地验证 payload 再打远程」推进，卡在本地无法执行，于是反复改偏移、改 gadget、改参数顺序，每次远程都 `dumped core`。
- 反汇编里 `main` 是 `sub esp,0x3c` + `lea eax,[esp+0x4]` + `call gets` 这种**完全可静态确定**的形态（无 canary、无 PIE、无随机化）。

## 步骤
1. **先判定「本地动态验证是否必要」**：无 PIE + 无 canary + 溢出点与偏移全部由反汇编唯一确定时，本地跑只是复述静态结论，**不是必需步骤**。把预算从「搭 qemu」转到「把静态证据逐条钉死」。
2. **把 payload 的每个槽位与反汇编逐条对齐**，写成可打印的自检表（这是替代动态验证的核心手段）：
   ```python
   import struct
   p32=lambda x: struct.pack('<I',x)
   OFF, WIN, EXIT, A1, A2 = 56, 0x080489a0, 0x0804e6a0, 0x308cd64f, 0x195719d1
   payload = b'A'*OFF + p32(WIN) + p32(EXIT) + p32(A1) + p32(A2)
   print(len(payload))                                  # 72
   print(hex(struct.unpack('<I',payload[OFF:OFF+4])[0]))        # 0x80489a0 == WIN
   print(hex(struct.unpack('<I',payload[OFF+4:OFF+8])[0]))      # 0x804e6a0 == EXIT
   print(hex(struct.unpack('<I',payload[OFF+8:OFF+12])[0]))     # 0x308cd64f == A1
   print(hex(struct.unpack('<I',payload[OFF+12:OFF+16])[0]))    # 0x195719d1 == A2
   print(b'\n' not in payload, b'\r' not in payload)            # True True（gets 安全）
   ```
   四个槽位全部回读一致 + 无换行字节 ⇒ 静态上已无自由度，可以直接投远程。
3. **用段映射把「立即数」翻译成「语义」**，这是静态验证里最容易漏的一环：`mov [esp],0x80bc388` 到底是 `flag.txt` 还是别的路径，必须读出来（见 `p_offset/p_vaddr` 换算），否则后门 `fopen` 失败会被误判成「偏移错」。
4. **远程投递一次，按返回形态归因**，不要连发多个变体：
   - `dumped core` / 连接断开 → 崩溃发生在**后门返回时**（返回地址槽无效）或偏移错位，先查返回地址槽；
   - 有输出但无 flag → 后门条件未满足（参数错）或 `fopen` 路径不存在；
   - 直接回显 flag → 完成。
5. **每次只改一个变量**（偏移 / 返回地址槽 / 参数顺序），并在记录里写清「这次改了什么、期望看到什么」。本次实测：偏移 60 → core；偏移 56 但漏 `exit` 槽 → core；偏移 56 + `exit` 槽 → flag。

## 证据
- 静态：`main` = `sub esp,0x3c; lea eax,[esp+0x4]; call gets; add esp,0x3c; ret`（无 `push ebp`）→ 偏移唯一为 56；`nm` 给出 `get_flag`/`exit` 地址；段映射读出 `0x80bc388="flag.txt"`、`0x80cdd68="rt"`。
- 自检：72 字节 payload 四个槽位回读全部等于预期常量，`b'\n' not in payload` 为 True。
- 远程：同一 payload 一次投递即回显 flag；此前两次失败分别对应「偏移多 4」与「漏 exit 槽」，均为静态可预判的错误。
- 反证：本地从未成功执行过该 ELF（沙箱无 i386 执行环境），但静态证据链完整，说明「本地跑通」不是必要条件。

## 坑
- **别把「本地跑不起来」当成分析未完成**：无 PIE/无 canary 的题，静态证据足以定 payload；把时间花在装 qemu/docker 上通常得不偿失。
- **别在远程盲试偏移**：每次 `dumped core` 都消耗一次交互且信息量极低；先用自检表把槽位钉死，再投一次。
- **别把 `dumped core` 一律归因为偏移错**：后门返回地址无效（没填 `exit`）同样表现为 core，且发生在「看起来已经成功」之后。
- **别忽略「远程不打印提示」**：本地 `process()` 有 banner、靶机没有时，`recvuntil` 会超时；直接 `sendline`。
- **别用 `objdump -d` 全量输出做判断**：静态链接二进制 70 万字节，输出必被截断；一律 `--start-address/--stop-address` 定点 dump。
