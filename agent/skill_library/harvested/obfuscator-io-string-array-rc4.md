---
id: obfuscator-io-string-array-rc4
name: obfuscator.io 字符串数组还原：atob→decodeURIComponent→RC4，异或的是码点不是字节
description: 还原 obfuscator.io 风格「base64 + 调用点传 RC4 密钥」字符串数组时，按 JS 语义复现 decodeURIComponent（UTF-8 解码）后，RC4 必须异或 charCodeAt 码点（可 >255）而非原始字节。
tags: [web, reverse, harvested]
stage: search
domain: [web, reverse]
phase: expert
source: harvested
imported_at: 2026-11-27
---

# obfuscator.io 字符串数组还原：atob→decodeURIComponent→RC4，异或的是码点不是字节

## 触发信号
- 静态站点 JS 里出现 `_0x57fd('0x1','dhCd')` 这类「索引 + 调用点短密钥」的字符串数组调用：第一个参数是索引，第二个是**调用点传入的短密钥**。
- 函数体含 `atob`、拼 `%XX` 串、`decodeURIComponent`、`charCodeAt`/`fromCharCode` 与一个 RC4 风格的 KSA/PRGA 循环。
- 语义锚点（`flag`/`alert`/`win`/`coin`）通常在调用点附近。

## 步骤
1. 抓全 JS（`http_batch` 一次拉 `/src/*.js`、`/src/views/*.js`），grep 锚点定位文件，读解码函数体。
2. 逐行把函数体翻译成 Python，**严格按 JS 语义**，三步：
   - `atob(b64)` → `base64.b64decode`，得原始字节；
   - 拼 `%XX` 串后 `decodeURIComponent`：它把 %XX 当 **UTF-8** 解码，等价 `urllib.parse.unquote_to_bytes(pct).decode('utf-8')`；
   - 得到的 JS 字符串里，`charCodeAt(i)` 返回的是**码点（可 >255）**——RC4 的 PRGA 用 `ord(ch)` 码点异或，再 `chr()` 拼回。
3. RC4 用标准 KSA/PRGA；key 取**调用点第二个参数**（不是全局 key），是 ASCII 字节；「索引 → key → 密文」三者成对抄。
4. 每个调用点分别解；多段 flag 常拆在不同分支（如 `coin == 0xc8` 与 `coin > 0xf4240`），全部解出再拼接。

## 证据/验证
- 正确时输出可读英文句子（如 `You really ... this is your flag1: XXX`）。
- 交叉验证：同一密文用 Python 手写实现与 Node 直接执行原函数，明文必须一致。

## 坑
- **最易错：把 decodeURIComponent 的结果当原始字节去异或**。keystream 与码点错位，输出「前几个字符像明文、后面全乱」（如 `co(\xe3\x83`、`co`Äp`），极易误判成 key 抄错而反复换 key。
- **判据**：解出前几个字符像明文、后面全乱 → 字节/码点语义错了，不是 key 错。
- **不要用 `raw.decode('latin-1')` 绕过 UTF-8 解码**——那是错误路径；decodeURIComponent 就是 UTF-8 解码。
- 若密文字节全为 ASCII（<0x80），码点恰好等于字节，看起来像「字节语义」，但原理仍是 UTF-8，别据此把 latin-1 当通用做法。
- **密钥与索引要配对**：同一索引在不同调用点可能配不同 key，抄错 key 只会得到乱码。
- 分支被代码钳制（如 `if (coin > 999999) coin = 999999`）导致运行时不可达时，**静态解密依然有效**，不要放弃该分支的密文。
