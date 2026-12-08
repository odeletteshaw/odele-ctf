---
id: pwdump-ntlm-lm-hash-triage
name: pwdump 哈希分诊：空口令占位常量排除 + LM 右半判长度 + NTLM(MD4/UTF-16LE) 精确校验
description: 附件是 user:RID:LM:NTLM::: 的 pwdump 行时，用空口令常量排除账号、用 LM 右半判断口令是否>7位，最终以 MD4(UTF-16LE) 复算 NTLM 做精确判定（hashlib 无 md4 时用 pycryptodome）。
tags: [crypto, misc, harvested]
stage: search
domain: [crypto, misc]
phase: expert
source: harvested
imported_at: 2026-11-30
---

# pwdump 哈希分诊：空口令占位常量排除 + LM 右半判长度 + NTLM(MD4/UTF-16LE) 精确校验

## 触发信号
- 附件（常为 zip 内单个 `pass.hash`/`*.txt`）每行形如 `用户名:RID:LM哈希:NTLM哈希:::`，7 个冒号字段、后 3 个为空，CRLF 换行。
- 出现内置账号名 `Administrator`(RID 500)、`Guest`(501)、`SUPPORT_388945a0`(1001)，以及一个 RID≥1000 的自定义账号（本题目标）。
- 题干只说「得到结果请包上外层花括号」，没有任何算法说明 —— 说明这是「认格式 + 复算哈希」题，不是多层编码题。

## 步骤
1. 解包并逐行 split(':')，打印 `user / RID / LM / NTLM`，确认字段数=7（`tail == ['','','']`）。
2. **用空口令占位常量做免费排除**（这两个值是固定的，与机器无关）：
   - 空 LM = `aad3b435b51404eeaad3b435b51404ee`（两段 7 字节半块都是 `aad3b435b51404ee`）
   - 空 NTLM = `31d6cfe0d16ae931b73c59d7e0c089c0`
   ```python
   EMPTY_LM='aad3b435b51404eeaad3b435b51404ee'; EMPTY_NT='31d6cfe0d16ae931b73c59d7e0c089c0'
   for p in rows:
       print(p[0], p[1], p[2]==EMPTY_LM, p[3]==EMPTY_NT, p[2][16:]==EMPTY_LM[:16])
   ```
   LM 与 NT 都为空常量 → 空口令，直接出局；LM 为空常量但 NT 非空 → LM 被禁用/未存（如 `SUPPORT_388945a0`），也不是「口令短」的证据。
3. **用 LM 右半判长度分档**：LM 把口令截断到 14 字符、转大写、拆 7+7 各做一次 DES。右半 `LM[16:]` 若等于 `aad3b435b51404ee` → 口令 ≤7 位；否则 >7 位，LM 只能给「前 7 位大写骨架」，**精确判据必须落在 NTLM 上**。
4. **NTLM 复算**：`NTLM = MD4(UTF-16LE(口令))`，区分大小写与分隔符。
   ```python
   from Crypto.Hash import MD4
   def nt_hash(pw): return MD4.new(pw.encode('utf-16-le')).hexdigest()
   ```
   候选口令来源：题面/目录名暗示、常见弱口令、`词根×后缀` 组合字典（见「哈希反查」卡）。命中后逐位比对 32 位小写 hex。
5. **大小写/分隔符矩阵自证**：把原样、全大写、下划线替换、去分隔符四种形态一起算，只有原样形态命中，才能证明「大小写与连字符是答案的一部分」，提交时不要改成大写骨架。

## 证据
- 本次：4 行 pwdump；Administrator/Guest 的 LM 与 NT 均为空口令常量（True/True）；`SUPPORT_388945a0` LM 空常量但 NT 非空（LM 未存形态）；目标账号 LM 右半 ≠ 空常量 → 口令 >7 位。
- `MD4.new(pw.encode('utf-16-le')).hexdigest()` 与附件 NT 字段逐位一致（True）；全大写、下划线替换、去分隔符三种变体全部 False → 明文唯一。
- 环境实测：`hashlib.new('md4', b'x')` 抛 `ValueError: unsupported hash type md4`（OpenSSL 3 默认 provider 禁用 MD4），必须用 pycryptodome 的 `Crypto.Hash.MD4`（或 `openssl dgst -md4 -provider legacy`）。

## 坑
- **别用 hashlib 算 NTLM**：`hashlib.new('md4')` 在 OpenSSL 3 下直接 ValueError，容易误判成「哈希类型猜错」而反复换算法。
- **编码必须是 UTF-16LE**：用 UTF-8 会得到「看起来像 32 位 hex 但永远对不上」的结果，这是本题最隐蔽的错。
- **别指望 LM 复现出附件值**：教科书 LM（DES 密钥=7 字节口令块补 0、明文 `KGS!@#$%`）在本题附件里复现不出，LM 字段只用来做「右半是否为空常量」的长度分档，不要花时间逆向 LM 构造。
- **别把 LM 破解工具输出的大写骨架当答案**：LM 丢大小写、丢第 8 位以后字符；最终提交形态以 NTLM 命中的原样串为准。
- **别把「LM 空常量」当成「口令为空」**：LM 被禁用时该字段就是空常量而 NT 非空，判空要 LM 与 NT 同时为空常量。
