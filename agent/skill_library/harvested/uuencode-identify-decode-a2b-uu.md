---
id: uuencode-identify-decode-a2b-uu
name: uuencode 识别与解码：首字符=字节数+32、chr(32+n) 六位组、a2b_uu 免补 padding
description: 纯文本密文含 < ] ` 等 uuencode 特征字符时，用首字符长度语义 + chr(32+n) 映射确认，binascii.a2b_uu 单层解码，补 ` 与不补等价
tags: [misc, crypto, harvested]
stage: search
domain: [misc, crypto]
phase: expert
source: harvested
imported_at: 2026-12-03
---

# uuencode 识别与解码：首字符=字节数+32、chr(32+n) 六位组、a2b_uu 免补 padding

## 触发信号
- 附件（常为 zip 内单个 txt）正文是一行**纯 ASCII 可打印**短串，长度 20~80，字符集混杂：大写字母 + 数字 + `<` `>` `]` `[` `$` `#` `%` `,` `.` `=`，**没有** `+` `/` 且不以 `=` 结尾的 base64 形态。
- 出现反引号 `` ` ``（0x60）或空格开头的行 —— 这是 uuencode 的「零值」字符，base64/base32/hex 都不会产生它。
- 目录名/文件名写着 `Unencode`、`uu`、`uudecode`、`uuencode`（出题人常把 uuencode 拼成 Unencode）。
- 团队在 base64/base32/hex/urlencode 之间反复试错，全部报错或出二进制垃圾。

## 步骤
1. **先做字符集分诊**，用报错本身排除其它编码（一次调用即可）：
   ```python
   import base64
   s = b'<载荷>'
   print(len(s), sorted(set(s)))
   for name, fn in [('b64', lambda x: base64.b64decode(x + b'='*(-len(x)%4))),
                    ('b32', lambda x: base64.b32decode(x + b'='*(-len(x)%8))),
                    ('hex', lambda x: bytes.fromhex(x.decode()))]:
       try: print(name, fn(s))
       except Exception as e: print(name, 'FAIL', type(e).__name__, e)
   ```
   典型报错：base64 → `number of data characters (N) cannot be 1 more than a multiple of 4`；base32 → `Non-base32 digit found`；hex → `non-hexadecimal number found ... at position k`。三条都失败 + 含 `<`/`]` → 直接转 uuencode。
2. **用首字符做长度自校验**（uuencode 独有的结构证据）：每行第一个字符是 `chr(32 + 本行字节数)`。
   ```python
   print(chr(s[0]), '->', s[0]-32, 'bytes')            # 首字符 - 32 = 本行明文字节数
   print(len(s)-1, 'payload chars ->', ((n+2)//3)*4)   # 每 3 字节编成 4 个字符
   ```
   若 `s[0]-32` 与「解码后应有的明文长度」吻合（例如明文是 `xxx{...}` 形态），即确认是 uuencode 而非巧合。
3. **一行解码**：`binascii.a2b_uu(s)`。**不需要补 padding**，补 `` ` `` 结果相同（实测三种写法输出一致）。
4. **手写一遍做独立复算**（防止库函数静默截断）：
   ```python
   def uudecode(line):
       n = line[0] - 32; out = bytearray()
       for i in range(1, len(line), 4):
           g = [(c - 32) & 0x3f for c in line[i:i+4]]
           out += bytes([(g[0]<<2)|(g[1]>>4), ((g[1]&0xf)<<4)|(g[2]>>2), ((g[2]&3)<<6)|g[3]])
       return bytes(out[:n])
   ```
   与 `a2b_uu` 输出逐字节相同才算确认。
5. 解出目标格式（`xxx{...}`）就停手，不再套第二层解码。

## 证据
- 33 字符载荷，字符集 `#$%.,0-9<=>A-Z]`（21 种），首字符 `8` → 24 字节；`a2b_uu` 与手写 `uudecode` 输出完全一致，且补 `` ` ``/`` `` `` 与不补三者结果相同。
- 反证：base64/base32/hex 三种解码全部抛异常（报错文本见步骤 1），排除「多层编码」假设。

## 坑
- **别把 uuencode 当 base64 硬解**：`base64.b64decode` 默认 `validate=False` 会**静默丢弃**非法字符并返回垃圾字节，看起来「解出来了」但内容是乱码，容易误判成「还有一层加密」。判据：先看字符集里有没有 `<` `]` `` ` ``，有就不是 base64。
- **首字符不是数据**：uuencode 每行第一个字符是长度字节（`chr(32+n)`），直接把它当数据参与解码会整体错位。`a2b_uu` 已处理，手写实现必须从 `line[1:]` 起算。
- **padding 不是必需的**：uuencode 用 `` ` ``（0x60）表示 0，行尾不足 4 字符时补 `` ` ``；但 `binascii.a2b_uu` 对完整行不要求补齐，别因为「长度不是 4 的倍数」就判定格式不对。
- **`Unencode` 是拼写错误但就是提示**：出题人常把 uuencode 写成 Unencode/Unicode 之类，别因为拼写不对就排除这条线索。
- **别在 zip 容器层过度挖掘**：条目只有 1 目录 + 1 小 txt、`flag_bits=0`、无注释时，就是纯编码题，不需要走 zip 明文攻击/口令爆破。
