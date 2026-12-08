---
id: i386-pie-ebx-got-base-lea-address-math
name: i386 PIE 地址换算：get_pc_thunk.bx 下一条指令 + add 立即数 = GOT 基址，再解 lea [ebx±imm]
description: 32 位 PIE 下用 get_pc_thunk.bx 的下一条指令地址 + add 立即数算出 GOT 基址，再把 lea [ebx±imm] 换算成全局变量与 .rodata 字符串真实地址
tags: [pwn, reverse, harvested]
stage: search
domain: [pwn, reverse]
phase: expert
source: harvested
imported_at: 2026-12-04
---

# i386 PIE 地址换算：get_pc_thunk.bx 下一条指令 + add 立即数 = GOT 基址，再解 lea [ebx±imm]

## 触发信号
- `file` 报 `ELF 32-bit LSB pie executable, Intel 80386`，`not stripped`，但环境里 `readelf` 不可用（`FileNotFoundError`），只有 `objdump` / `nm` / `file`。
- 反汇编里出现 `call __x86.get_pc_thunk.bx` 紧跟 `add ebx, <imm>`，之后所有全局访问都是 `lea eax,[ebx+imm]` / `lea eax,[ebx-imm]`。
- 需要把 `[ebx±imm]` 换算成真实地址（全局变量、格式串、`/bin/sh`），但 objdump 只给相对偏移，团队开始「猜基址」或直接放弃 PIE 分析。

## 步骤
1. **先算 ebx（GOT 基址）**，这是所有换算的锚点。`__x86.get_pc_thunk.bx` 的语义是 `mov ebx, [esp]`（把返回地址装进 ebx），所以 ebx = **`call` 指令的下一条指令地址**：
   ```
   1285: e8 66 fe ff ff   call 0x10f0 <__x86.get_pc_thunk.bx>
   128a: 81 c3 76 2d 00 00 add ebx, 11638
   ```
   ebx = 0x128a + 11638 = 0x128a + 0x2d76 = **0x4000**（GOT 基址，与 `objdump -R` 里 `R_386_JUMP_SLOT` 的偏移区间一致，可交叉验证）。
2. **objdump 常把立即数打成十进制**，先 `hex()` 再算，别手算错：`hex(11638)=0x2d76`、`hex(96)=0x60`、`hex(-8184 & 0xffffffff)=0xffffe008`。
3. **正偏移 = 全局变量**：`lea eax,[ebx+96]` → 0x4000+0x60 = **0x4060**，与 `objdump -t` 的 `var` 地址逐字节吻合（这是最好的自校验）。
4. **负偏移 = `.rodata` 字符串**（PIE 下 `.rodata` 在 GOT 之前）：`lea eax,[ebx-8166]` → 0x4000-0x1fe6 = **0x201a**。把 main 里所有 `lea eax,[ebx-imm]` 都换算一遍，得到一张「地址 → 用途」表：
   ```
   0x2008 puts 提示  0x201a scanf 格式串  0x201d printf 格式串
   0x202b puts 提示  0x203d "/bin/sh"     0x2045 "something wrong! val is %d"
   ```
5. **用 section 映射回读字节验证语义**（不要只信地址）：
   ```python
   import struct
   d=open('attachment.bin','rb').read()
   e_shoff=struct.unpack_from('<I',d,32)[0]
   e_shentsize,e_shnum,e_shstrndx=struct.unpack_from('<HHH',d,46)
   secs=[struct.unpack_from('<IIIIII',d,e_shoff+i*e_shentsize) for i in range(e_shnum)]
   shstr=secs[e_shstrndx]; st=d[shstr[4]:shstr[4]+shstr[5]]
   def rd(v,n=40):
       for s in secs:
           nm=st[s[0]:st.find(b'\0',s[0])].decode()
           if nm in ('.rodata','.data') and s[3]<=v<s[3]+s[5]:
               o=s[4]+(v-s[3]); return d[o:o+n]
   print(rd(0x203d))   # b'/bin/sh\x00something wrong! val is %d\x00'
   print(rd(0x201a))   # b'%s\x00%s, Welcome!\n\x00...'
   ```
   注意 `.rodata` 的 `addr` 与文件 `off` 常相等（本例都是 0x2000），但**必须从 section header 读**，别假设。
6. **`objdump -R` 交叉验证基址**：`R_386_JUMP_SLOT printf` 落在 0x400c 附近 → 说明 GOT 基址 0x4000 正确；若算出的 ebx 与 GOT 区间不符，说明 `call` 下一条指令地址取错了。

## 证据
- `objdump -d`：`1285: call 0x10f0 <__x86.get_pc_thunk.bx>` / `128a: add ebx, 11638`；`hex(0x128a+11638)=0x4000`。
- `objdump -t`：`00004060 g O .bss 0000003c var`，与 `lea eax,[ebx+96]` 换算的 0x4060 完全一致。
- section 映射回读：`0x203d → b'/bin/sh\x00...'`、`0x201a → b'%s\x00...'`、`0x2045 → b'something wrong! val is %d\x00'`，与 main 里各 `lea` 的用途一一对应。
- `objdump -h`：`.rodata addr 0x2000 off 0x2000 size 0x60`、`.bss addr 0x4040 size 0x5c`。

## 坑
- **ebx 不是 `call` 指令本身的地址**，而是**下一条指令**的地址（thunk 里 `mov ebx,[esp]` 取的是返回地址）。差 5 字节会让所有换算整体偏移，且偏移量看起来「像对的」，极难发现。
- **负偏移不要用有符号直觉**：`lea eax,[ebx-8166]` 里 8166 是十进制，`hex(8166)=0x1fe6`，0x4000-0x1fe6=0x201a。若误把 8166 当十六进制会得到荒谬地址。
- **`objdump -s -j .bss` 会输出 `<skipping contents of bss section>`**：`.bss` 在文件里不占字节，想看全局变量布局只能用 `objdump -t`（符号地址+大小）或 `objdump -h`（段范围），别以为 dump 失败是附件损坏。
- **`readelf` 缺失不等于无法分析**：`objdump -h/-t/-R/-s` 已覆盖段表、符号表、重定位、段内容，足够完成 PIE 下的地址换算。
