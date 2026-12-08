---
id: phpjiami-five-layer-decrypt-pipeline
name: PHPJiaMi 源码解密：字节折半→base64→倒序循环XOR→zlib→ROT13 五层管线
description: 泄露的 .php.bak 开头是「PHP Encode by PHPJiaMi.Com」且含高字节密文 blob 时，按五层管线还原真身；密钥种子从原始字节提取、XOR 方向先倒序、zlib 魔数做方向校验。
tags: [web, reverse, harvested]
stage: search
domain: [web, reverse]
phase: expert
source: harvested
imported_at: 2026-12-02
---

# PHPJiaMi 源码解密：字节折半→base64→倒序循环XOR→zlib→ROT13 五层管线

## 触发信号
- 泄露面扫到 `.php.bak` / `.php`，开头是 `<?php /* PHP Encode by http://Www.PHPJiaMi.Com/ */`。
- 文件结构是「混淆壳 + `?>` 之后的一段高字节密文 blob」，主流程读自身、切 blob、解密、`eval`。
- 变量名/函数名全是 0x80–0xFF 高字节（PHP 标识符允许），肉眼不可读。
- 混淆壳里能读出 `bWQ1`/`b3Jk`/`c3RybGVu`/`Y2hy` 这几个 base64 常量，分别解出 `md5`/`ord`/`strlen`/`chr`。

## 步骤
1. **从原始字节提取密钥种子，别手抄**：密钥种子是高字节（如 `\xf3\xf7\xf8\xe9\xf2\xf8`），文本编辑器复制会经 UTF-8 转写变多字节导致 md5 错。密钥本体 = `md5(种子).hexdigest()`（32 字节 hex 串）。
2. 按五层管线解密 blob：
   ```python
   blob = data[data.find(b'?>') + 2:].rstrip()
   if blob.endswith(b';'): blob = blob[:-1]          # 末尾 ';' 是语句终止符，不属于密文
   s = bytearray()
   for c in blob:
       if c < 245:
           s.append(c // 2 if 144 < c < 245 else c)   # 折半还原成可打印 base64 字符
   dec = base64.b64decode(bytes(s[:len(s)//4*4]))      # PHP 宽容：不足 4 的余数丢弃
   key = hashlib.md5(bytes.fromhex('f3f7f8e9f2f8')).hexdigest().encode()
   r = bytes(dec[j] ^ key[::-1][j % 32] for j in range(len(dec)))  # XOR 先倒序
   if r[:1] == b'x': r = zlib.decompress(r)           # 首字节 78 是 zlib 魔数
   return codecs.decode(r.decode('utf-8','replace'), 'rot13')  # 解压结果 rot13（<?cuc = <?php）
   ```
3. 解密后是真实 PHP 源码，逐行核对漏洞机理，别照抄流传的 WP。

## 证据
- 本次 `index.php.bak` 5795 字节解出 4319 字符源码，`UploadFile.class.php.bak` 6139 字节解出 3977 字符，均还原出 `<?php` 真身。

## 坑
- **别手抄密钥种子**：高字节复制会变多字节，`md5` 就错；必须从原始字节流按位置提取。
- **XOR 方向先倒序**：密钥出场 `key[::-1]` 再循环；正序 XOR 首字节不会是 `78 DA`，zlib 魔数就是方向校验器。
- **base64 前截到 4 的倍数**：PHP 的 base64_decode 宽容丢弃末尾余数，Python 否则 `Incorrect padding`。
- **blob 末尾的 `;` 不属于密文**：先剥离再解密。
- **解压后还有一层 ROT13**：特征 `<?cuc` = `<?php`；漏掉这层会得到「看起来像 PHP 但 <? 变成 <?cuc」的乱码。
