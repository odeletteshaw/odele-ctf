---
id: elf-header-manual-parse-ident-offset-selfcheck
name: 无 readelf 时手工解析 ELF 头：e_ident 单独跳过 + 字段自校验，别把 16s 塞进 struct
description: macOS/无 binutils 环境下用 struct 手工解析 ELF64 头：e_ident 必须单独跳过从偏移 16 起解，并用 e_ehsize/e_phentsize/e_shentsize 三个常量自校验，否则字段整体错位。
tags: [pwn, reverse, harvested]
stage: search
domain: [pwn, reverse]
phase: expert
source: harvested
imported_at: 2026-12-03
---

# 无 readelf 时手工解析 ELF 头：e_ident 单独跳过 + 字段自校验，别把 16s 塞进 struct

## 触发信号
- 环境里 `readelf` / `objdump` / `nm` 全部 `FileNotFoundError`（典型：macOS 宿主、精简容器），但 `file` 可用、`objdump` 有时可用有时不可用。
- 于是改用 `struct.unpack` 手工解析 ELF 头，结果出现**荒谬值**：`e_shentsize=11`、`e_shnum` 巨大、section 名全是空串、`type` 出现 `131072`、`addr` 出现 `0x1b00000000000000` 这种明显是「字节被错位拼接」的数字。
- 团队开始怀疑「附件损坏」「不是标准 ELF」「需要装 binutils」，反复重试同一段解析代码。

## 步骤
1. **先确认魔数与位宽**，别急着解字段：
   ```python
   b = open('attachment.bin','rb').read()
   print(len(b), b[:4].hex(), b[4], b[5])   # 7f454c46 / 2=ELF64 / 1=LSB
   ```
2. **关键：`e_ident` 是 16 字节定长数组，必须单独跳过，从偏移 16 开始解 13 个字段**。Elf64_Ehdr 在 `e_ident[16]` 之后的布局是：
   ```
   e_type H | e_machine H | e_version I | e_entry Q | e_phoff Q | e_shoff Q |
   e_flags I | e_ehsize H | e_phentsize H | e_phnum H | e_shentsize H | e_shnum H | e_shstrndx H
   ```
   ```python
   import struct
   names = ['e_type','e_machine','e_version','e_entry','e_phoff','e_shoff','e_flags',
            'e_ehsize','e_phentsize','e_phnum','e_shentsize','e_shnum','e_shstrndx']
   d = dict(zip(names, struct.unpack_from('<HHIQQQIHHHHHH', b, 16)))
   ```
3. **用三个「恒定常量」做自校验**（这是唯一能立刻发现错位的判据，ELF64 下它们永远不变）：
   ```python
   assert d['e_ehsize']    == 64   # 0x40
   assert d['e_phentsize'] == 56   # 0x38
   assert d['e_shentsize'] == 64   # 0x40
   ```
   任一不成立 ⇒ 字段错位，回去检查偏移，**不要**继续拿这些值去解 program header / section header（会连锁全错）。
4. **错误写法复现（本次实测）**：把 `e_ident` 也塞进格式串
   ```python
   bad = struct.unpack_from('<16sHHIQQQIHHHHHH', b, 0)
   bad[10]   # -> 11  ← 本该是 e_shentsize=64
   ```
   因为 `16s` 之后字段顺序与真实布局差一位（真实布局里 `e_version` 是 I 紧跟两个 H，而 `16sHHI...` 把 `e_version` 当成了 H），后续全部右移，`e_shentsize` 读到的是 `e_phnum` 的高字节。
5. **解析 program header / section header 时同样先自校验**：`e_phnum` 条 × `e_phentsize` 字节必须落在文件内（`e_phoff + e_phnum*e_phentsize <= len(b)`），section 同理；越界即说明头解析错了。
6. 拿到正确的 `e_shoff/e_shentsize/e_shnum/e_shstrndx` 后，section header 用 `<IIQQQQIIQQ`（name, type, flags, addr, offset, size, link, info, addralign, entsize），symtab 用 `<IBBHQQ`（st_name, st_info, st_other, st_shndx, st_value, st_size）。

## 证据
- 本次实测正确解析：`e_type=3(ET_DYN/PIE)`、`e_machine=0x3e`、`e_entry=0x1050`、`e_phoff=0x40`、`e_shoff=0x3960`、`e_ehsize=0x40`、`e_phentsize=0x38`、`e_phnum=0xb`、`e_shentsize=0x40`、`e_shnum=0x1e`、`e_shstrndx=0x1d`，三个自校验断言全部通过。
- 错误写法 `struct.unpack_from('<16sHHIQQQIHHHHHH', b, 0)[10]` 返回 `11`，与正确值 `64` 不符 —— 这正是执行记录里「section 名全空、type=131072、addr=0x1b00000000000000」的根因。
- 同一份二进制用 `objdump -d` / `objdump -s -j .rodata` 交叉验证：`main` 在 `0x1135`、`.rodata@0x2004` 为 `/bin/sh`，与手工解析出的地址一致。

## 坑
- **别把 `e_ident` 当普通字段塞进格式串**：`16s` 看似「跳过 16 字节」，但后续字段类型序列必须与真实布局严格一致；一旦错一位，所有值都变成「看起来像随机数」的垃圾，且不会抛异常。
- **别用「值看起来合理」当校验**：`e_shnum=30` 和 `e_shentsize=11` 都不会报错，只有常量断言（64/56/64）能抓住错位。
- **别因为解析失败就断定附件损坏或去装 binutils**：先跑常量断言；本次附件完全正常，是解析代码错。
- **`objdump` 可用时优先用它**：手工解析只在无 binutils 时兜底；两者结果必须一致，不一致时以 `objdump` 为准并回头查自己的 struct 格式。
- **`file` 的输出不能替代解析**：`file` 只给 PIE/not stripped 这类结论，拿不到 `e_shoff`、section 表、symtab，后续找 `main`/`.rodata` 仍需要自己解。
