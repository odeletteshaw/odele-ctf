---
id: mingw-pe-slash-section-name-stringtable-resolve
name: MinGW PE 的 /4 /29 节名是字符串表偏移：还原后才知道哪些节是 DWARF 调试数据
description: PE 节名显示为 /4 /14 /29 时，按「斜杠+十进制偏移」去 COFF 字符串表还原真名；还原后 /29 等是 .debug_info，不是隐藏代码节，避免把调试数据当第二层校验。
tags: [reverse, misc, harvested]
stage: search
domain: [reverse, misc]
phase: expert
source: harvested
imported_at: 2026-12-03
---

# MinGW PE 的 /4 /29 节名是字符串表偏移：还原后才知道哪些节是 DWARF 调试数据

## 触发信号
- 手工解析 PE 节表（或 `objdump -h`）时，节名出现 `/4`、`/14`、`/29`、`/41`、`/55`、`/67`、`/80` 这类「斜杠 + 十进制数字」。
- 团队据此推断「有异常节，可能藏了密钥表/第二层校验」，于是去 hexdump 这些节、甚至怀疑有加壳。
- 典型来源：MinGW/GCC 编译的 PE（导入表只有 KERNEL32 + msvcrt，`.rdata` 里有 `Mingw runtime failure:`）。

## 核心事实
PE 的节名域只有 8 字节。名字超过 8 字符时，链接器写入 `/` + **该名字在 COFF 字符串表里的十进制字节偏移**（不是索引、不是序号）。字符串表紧跟在符号表之后，开头 4 字节是自身总长度。

## 步骤
1. **先按 COFF FileHeader 正确取字段**（`pe+4` 起，别用 `pe+8`）：
   ```python
   import struct
   data = open('exe.bin','rb').read()
   pe = struct.unpack_from('<I', data, 0x3c)[0]
   # Machine H, NumberOfSections H, TimeDateStamp I, PointerToSymbolTable I,
   # NumberOfSymbols I, SizeOfOptionalHeader H, Characteristics H
   mach, nsec, ts, symptr, nsym, optsz, chars = struct.unpack_from('<HHIIIHH', data, pe+4)
   strtab = symptr + nsym*18
   strsz  = struct.unpack_from('<I', data, strtab)[0]
   assert strtab + strsz == len(data)   # 自校验：字符串表正好收尾
   ```
2. **还原每个节名**：
   ```python
   so = pe + 24 + optsz
   for i in range(nsec):
       o = so + i*40
       name = data[o:o+8].rstrip(b'\0')
       vs, va, rs, ra = struct.unpack_from('<IIII', data, o+8)
       if name.startswith(b'/') and name[1:].isdigit():
           off = int(name[1:])
           name = data[strtab+off : data.find(b'\0', strtab+off)]
       print(name, hex(va), hex(vs), hex(ra), hex(rs))
   ```
3. **按还原后的名字决定要不要看**：`.eh_frame` / `.debug_aranges` / `.debug_info` / `.debug_abbrev` / `.debug_line` / `.debug_frame` / `.debug_loc` 全是编译器产物，**不含校验逻辑**，直接跳过；只有还原出非标准名字（如 `.mysec`）才值得 hexdump。

## 证据（本次实测）
- 错误写法 `struct.unpack_from('<II', data, pe+8)` 把 `TimeDateStamp` 当成了 `PointerToSymbolTable`，得到 `symptr=0x569e6840`、`nsym=14848`，字符串表偏移算成 1453489216 → `struct.error: requires a buffer of at least 1453489220 bytes`。改成 `pe+4` 的 7 字段格式后 `symptr=0x3a00, nsym=654`，`strtab=0x67fc, size=0xb84, end=0x7380 == len(data)`，自校验通过。
- 还原结果：`/4→.eh_frame`、`/14→.debug_aranges`、`/29→.debug_info`、`/41→.debug_abbrev`、`/55→.debug_line`、`/67→.debug_frame`、`/80→.debug_loc`。此前被怀疑「藏了第二层校验」的 `/29`（0xcf6 字节）就是 DWARF `.debug_info`。
- 反证：`objdump -h` 对同一文件直接打印 `.eh_frame`/`.debug_info` 等真名（GNU objdump 会自己查字符串表），说明这些节名本来就有，只是手工解析时没还原。

## 坑
- **`/N` 里的 N 是字符串表内偏移，不是节序号**：`/4` 不是「第 4 节」，`/29` 也不是「第 29 节」。
- **COFF 头字段偏移别记错**：`PointerToSymbolTable` 在 `pe+12`、`NumberOfSymbols` 在 `pe+16`；从 `pe+8` 起解会把 `TimeDateStamp` 当指针，得到天文数字偏移并抛 `struct.error`。用 7 字段一次性解最稳。
- **别把 `.debug_*` 当隐藏代码**：它们体积可能比 `.text` 还大（本次 `.debug_info` 0xcf6 vs `.text` 0xdc0），很容易被误判成「主逻辑藏在异常节里」，从而白读几千字节 DWARF。
- **字符串表长度自校验**：`strtab + strsz == len(data)` 成立说明既没算错偏移，也说明文件末尾没有 overlay 追加数据（本次 0x7380 == 文件大小）。
- 若 `objdump` 可用，`objdump -h` 已经给出还原后的节名，不必手工解析；手工解析只在无 binutils 或需要精确控制时用。
