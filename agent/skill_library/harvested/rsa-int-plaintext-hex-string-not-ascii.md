---
id: rsa-int-plaintext-hex-string-not-ascii
name: RSA 已知 p/q/e/c 解出整数明文：按「十进制→hex 串」取 flag，别当 ASCII 字节
description: p/q/e/c 全给的 RSA 题，m=pow(c,d,n) 得到整数后，flag 内容常是该整数的十六进制串（hex(m)[2:]），而非 m 的 ASCII 字节；附自证与误判排除。
tags: [crypto, harvested]
stage: search
domain: [crypto]
phase: expert
source: harvested
imported_at: 2026-11-30
---

# RSA 已知 p/q/e/c 解出整数明文：按「十进制→hex 串」取 flag，别当 ASCII 字节

## 触发信号
- 附件（zip 内单个 txt）给出完整 RSA 参数：`p = …`、`q = …`、`e = 65537`、`c = …`，题干只说「用 RSA 解密 secret message」。
- 解出 `m = pow(c, d, n)` 后，`m` 的十进制位数明显偏短（十几到二十几位），既不是可读 ASCII，也不是「看起来像随机大数」的完整模长。
- 把 `m` 转字节得到的是**不可打印字节**（如 `b'\x12\x05\x8eC\xd9\xe0\xc2%Y\xc1\x97t'`），但 `hex(m)` 去掉 `0x` 后是**纯小写十六进制、长度偶数**的串。

## 步骤
1. 解包并按 UTF-8/GBK 兜底读题面，用带标签正则抽参数（别手抄长整数）：
   ```python
   import re, zipfile, os
   z = zipfile.ZipFile([f for f in os.listdir('.') if f.endswith('.zip')][0])
   name = [i.filename for i in z.infolist() if not i.is_dir()][0]
   raw = z.read(name)
   try: s = raw.decode('utf-8')
   except UnicodeDecodeError: s = raw.decode('gbk')
   g = lambda k: int(re.search(rf'{k}\s*=\s*(\d+)', s).group(1))
   p, q, e, c = g('p'), g('q'), g('e'), g('c')
   ```
2. 标准解密：
   ```python
   n = p*q; phi = (p-1)*(q-1)
   d = pow(e, -1, phi)          # 先 assert gcd(e, phi)==1
   m = pow(c, d, n)
   ```
3. **两种候选同时打印，再按形态选**：
   ```python
   print(m)                                  # 十进制
   print(hex(m)[2:])                         # 十六进制串（本题答案形态）
   print(m.to_bytes((m.bit_length()+7)//8, 'big'))   # 字节形态
   ```
   若字节形态不可打印、而 hex 串是偶数长度纯 hex，则 flag 内容 = `hex(m)[2:]`。
4. 自证（必做）：
   - `pow(m, e, n) == c % n`（往返一致）；
   - `(e*d) % phi == 1`；
   - 答案长度与形态自洽：hex 串长度 = 2 × 字节数，且 `m.bit_length()` 与 hex 串首位非 0 一致。

## 证据
- 本次：`m = 5577446633554466577768879988`，`hex(m) = 0x12058e43d9e0c22559c19774`；`m.to_bytes(11,'big')` 得到 11 个不可打印字节，而 `hex(m)[2:]` 是 22 位纯 hex 串，与「flag 内为 hex 串」的形态吻合；`pow(m,e,n)==c` 成立。
- 反证：把十进制 `m` 当数字串做 a=1..26 字母映射，得到 `eeggddffcceeddffegggfhhgiihh` 这类无意义重复串；按 3 位一组转 ASCII 也越界/不可打印 → 排除「十进制数字编码」与「ASCII 字节」两种误判。

## 坑
- **别默认 `m` 就是 ASCII 明文**：很多入门 RSA 题把 flag 内容直接当整数（或当 hex 串）加密，`long_to_bytes(m)` 出来是乱码是正常现象，不是解错了。
- **`to_bytes` 长度要按 `bit_length` 算**：写死 `to_bytes(11)` 之类会 `OverflowError: int too big to convert`；用 `(m.bit_length()+7)//8`。
- **hex 串大小写与 `0x` 前缀**：提交时去掉 `0x`，按题目/平台惯例用小写；不要自作主张补前导 0 到固定长度。
- **别在十进制数字上做字母映射**：`m` 的十进制位串看起来「像编码」，但 1..26 映射会产出大量重复字母，是典型假阳性；先看 hex 形态。
- **`d` 与 `m` 别混**：题干要求「decode the secret message」时答案是 `m` 的表示，不是 `d`；反之若题干要求求 `d`，则不要再去解 `c`。
