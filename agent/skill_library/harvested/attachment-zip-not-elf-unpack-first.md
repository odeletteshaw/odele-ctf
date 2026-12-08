---
id: attachment-zip-not-elf-unpack-first
name: disassemble 报「工作区没有 ELF 附件」时先 file 判容器格式：zip 内单文件需解压后再分析
description: pwn 附件名为 attachment.bin 但实为 zip 时，disassemble 直接报无 ELF；用 file/魔数判容器格式，解压出内部 ELF 再 objdump/nm，别误判附件未下发。
tags: [pwn, reverse, harvested]
stage: search
domain: [pwn, reverse]
phase: expert
source: harvested
imported_at: 2026-12-04
---

# disassemble 报「工作区没有 ELF 附件」时先 file 判容器格式：zip 内单文件需解压后再分析

## 触发信号
- 工作目录里确实有 `attachment.bin`（几 KB），但 `disassemble` 工具返回 `Error: 工作区没有 ELF 附件（附件可能还没下载，或这道题无附件）`。
- 团队据此判断「附件没下发 / 需要等用户补附件 / 去读 harness 源码」，开始空转。
- 实际 `file attachment.bin` 输出 `Zip archive data, at least v2.0 to extract, compression method=deflate` —— 附件是**压缩包**，只是扩展名被改成 `.bin`。

## 步骤
1. **先做格式判定，不要先信工具报错**。工具只认「工作区顶层是 ELF」，不认容器：
   ```python
   import os, subprocess
   p = 'attachment.bin'
   print(os.path.getsize(p))
   print(subprocess.run(['file', p], capture_output=True, text=True).stdout)
   print(open(p,'rb').read(4).hex())   # 504b0304 = PK\x03\x04 → zip；7f454c46 → ELF
   ```
   魔数比 `file` 更可靠（`file` 在精简环境里可能缺失）。
2. **按魔数分诊**：`504b0304` → zip（用 `zipfile`）；`1f8b` → gzip；`425a68` → bzip2；`fd377a585a00` → xz；`7f454c46` → 真 ELF（此时才该怀疑工具路径问题）。
3. **解压到临时目录，列出内部文件与大小**，确认里面是单个 ELF 而不是多层嵌套：
   ```python
   import zipfile
   z = zipfile.ZipFile('attachment.bin')
   print(z.namelist())
   for i in z.infolist(): print(i.filename, i.file_size)
   z.extractall('/tmp/x')
   ```
   注意 `file_size` 是解压后大小：本次 2726 字节的 zip 解出 8592 字节的 `pwn`，说明是正常 deflate，不是 zip 炸弹。
4. **对解压出的文件重新跑 `file` / `nm` / `objdump`**，后续所有分析都指向 `/tmp/x/pwn` 这个真实路径（`disassemble` 工具仍会失败，因为它只看工作区顶层，所以改用 `run_python` + `subprocess` 调 `objdump -d` / `nm`）：
   ```python
   import subprocess
   print(subprocess.run(['file','/tmp/x/pwn'],capture_output=True,text=True).stdout)
   print(subprocess.run(['nm','/tmp/x/pwn'],capture_output=True,text=True).stdout)
   o = subprocess.run(['objdump','-d','--no-show-raw-insn','/tmp/x/pwn'],
                      capture_output=True,text=True).stdout
   i = o.find('<main>:'); print(o[i:i+900])
   ```
5. **顺手核对工作区里的 `snippet_*.py`**：这类文件是上一轮 `run_python` 的代码快照，文件名每轮都会变（`snippet_3f425f17.py` → `snippet_d99903c0.py`），**不要硬编码文件名去 open**，用 `glob.glob(d+'snippet*')` 遍历，否则会 `FileNotFoundError` 并浪费一轮。

## 证据
- `file attachment.bin` → `Zip archive data, at least v2.0 to extract, compression method=deflate`，大小 2726 字节；`disassemble` 同时报「工作区没有 ELF 附件」。
- `zipfile.ZipFile(...).namelist()` → `['pwn']`，`file_size=8592`；解压后 `file /tmp/x/pwn` → `ELF 64-bit LSB executable, x86-64, dynamically linked, not stripped`。
- 解压后 `nm` 直接给出 `backdooOo0r` / `main` / `init` 符号，`objdump -d` 正常输出 `main` 的 `subq $32,%rsp` + `__isoc99_scanf` 溢出点 —— 证明「解压前无法分析」纯粹是容器格式问题，不是附件缺失。
- 反证：若附件真缺失，`os.path.exists` 为 False 且 `file` 无输出；本次 `os.path.exists=True`、`getsize=2726`，说明文件在，只是不是 ELF。

## 坑
- **别把工具报错当事实**：`disassemble` 的「没有 ELF 附件」只说明「顶层没有可识别的 ELF」，不说明附件不存在。先 `os.path.exists` + `file`/魔数，再决定是「解压」还是「真缺附件」。
- **别只解压不换路径**：解压后仍对 `attachment.bin` 跑 `objdump` 会得到 `file format not recognized`，容易误判成「解压出来的文件损坏」。
- **别硬编码 `snippet_*.py` 文件名**：每轮 `run_python` 都会生成新名字的快照文件，用 glob 匹配前缀。
- **zip 内可能不止一层**：若 `namelist()` 里还是 `.zip`/`.tar.gz`，继续按魔数递归解一层，但先看 `file_size` 排除 zip 炸弹（解压后远大于压缩包数十倍时停手）。
