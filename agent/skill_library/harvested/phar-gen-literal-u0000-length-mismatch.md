---
id: phar-gen-literal-u0000-length-mismatch
name: phar_gen 的 \u0000 被写成字面 6 字符：私有属性长度不自洽导致反序列化静默失败
description: phar_gen 会把 \u0000 写成字面 6 字符而非真实 NUL 字节，导致 s:N 长度不自洽、unserialize 静默失败；生成后必须回读字节校验。
tags: [web, harvested]
stage: search
domain: [web]
phase: expert
source: harvested
imported_at: 2026-12-02
---

# phar_gen 的 \u0000 被写成字面 6 字符：私有属性长度不自洽导致反序列化静默失败

## 触发信号
- 用 `phar_gen` 生成 metadata 含**私有/受保护属性**的 phar（属性名需 `\0Class\0prop` 或 `\0*\0prop` 前缀）。
- 传入的 metadata 里用 `\u0000` 表示 NUL 字节（JSON 风格转义），生成后 base64 解码检查，发现 metadata 里出现的是**字面 6 字符 `\u0000`**，而不是 1 个 `0x00` 字节。
- 后果：`s:14:"\u0000Read\u0000filename"` 声明 14 字节，实际内容却是 20 字符 → 序列化串长度不自洽，PHP `unserialize` 直接失败（`phar://` 反序列化不触发，魔术方法不执行），表现为「payload 发出去了但什么都没发生」。

## 步骤
1. **生成后必须回读校验，不要直接发**。`phar_gen` 返回 base64，先本地解码：
   ```python
   import base64
   b = base64.b64decode(phar_b64)
   i = b.find(b'O:')                      # metadata 起点
   print(repr(b[i:i+120]))
   print("literal \\u0000 present?", b'\\u0000' in b)   # True = 坏了
   print("real NUL present?", b'\x00' in b)
   ```
2. **判定**：出现字面 `\u0000`（即字节序列 `5c 75 30 30 30 30`）→ metadata 已损坏，必须修正。
3. **修正方式（二选一）**：
   - 传 metadata 时改用**真实 NUL 字节**（Python 里 `'\x00'`，不要写成 `'\\u0000'` 或 `'\u0000'` 被二次转义）；
   - 或生成后**手工替换**：把 `b'\\u0000'` 替换成 `b'\x00'`，再重算 phar 的签名/校验（phar 尾部有 4 字节签名，直接改字节会破坏完整性，所以优先走第 1 种）。
4. **长度自检（必做，按原始字节算）**：
   ```python
   assert len(b'\x00Read\x00filename') == 14   # 1+4+1+8
   assert len(b'\x00Read\x00var')      == 9    # 1+4+1+3
   assert len(b'\x00*\x00cmd')         == 6    # 1+1+1+3
   ```
   规则：私有 = `1 + len(类名) + 1 + len(属性名)`；受保护 = `1 + 1 + 1 + len(属性名)`；公有 = `len(属性名)`。
5. **用 PHP 语义解析器回读自证**：写个小解析器按 `s:N:"..."` 逐段取长度，确认每段声明长度与实际字节数一致，再发请求。

## 证据
- `phar_gen(metadata='O:4:"Read":2:{s:14:"\u0000Read\u0000filename";...}')` → base64 解码后 metadata 为 `b'O:4:"Read":2:{s:14:"\\u0000Read\\u0000filename";...'`，`b'\\u0000' in b == True`，即字面反斜杠 + `u0000`。
- 该段声明 `s:14`，但引号内实际是 `\u0000Read\u0000filename` 共 20 字符 → 长度不自洽。
- 正确形态：`b'O:4:"Read":2:{s:14:"\x00Read\x00filename";s:5:"/flag";s:9:"\x00Read\x00var";s:4:"flag";}'`，其中 `len(b'\x00Read\x00filename') == 14`、`len(b'\x00Read\x00var') == 9`，与声明一致。
- 反证：同一 metadata 用真实 `\x00` 构造时，`b'\x00' in b == True` 且 `b'\\u0000' in b == False`，长度断言全部通过。

## 坑
- **`\u0000` 不是 NUL**：在 Python 字符串字面量里 `'\u0000'` 确实是 NUL，但一旦经过 JSON/工具参数序列化，很容易变成字面 6 字符。**永远在生成后回读字节确认**，不要相信「我传的是 NUL」。
- **长度按原始字节算，不按可见字符算**：`\0Class\0prop` 里的 NUL 各占 1 字节，`s:N` 的 N 必须把它们算进去；写成可见字符数是最常见错误。
- **别手工改 phar 字节**：phar 尾部有签名（MD5/SHA1/SHA256），直接替换字节会让签名失效，`phar://` 打开时报 `phar error: broken signature`。要么在生成前修正 metadata，要么重新生成。
- **`__wakeup` 会重置属性**：即使 metadata 正确，若目标类 `__wakeup` 重置了关键属性，需用 CVE-2016-7124（声明属性数 > 实际属性数，如 `O:4:"Read":3:{...2 个属性...}`）跳过；注意此时「声明数」与「实际数」不一致是**故意的**，别把它当成本卡的 bug 去「修正」。
- **`phar://` 需要 sink 是文件操作**：`file_exists`/`file_get_contents`/`getimagesize`/`filemtime` 等才会触发 metadata 反序列化；纯字符串比较不会。先确认 sink 类型再构造。
