---
id: placeholder-length-constrained-weak-password-guess
name: 无算法题面：用占位符位数当约束，枚举弱口令构造式（姓名首字母+生日）
description: 题面只给姓名/生日并声明无算法时，把 key{xxxxxxxxxx} 的占位符个数当硬约束，枚举「拼音全拼/首字母 + 生日」等构造式，位数唯一吻合者即答案。
tags: [misc, crypto, harvested]
stage: search
domain: [misc, crypto]
phase: expert
source: harvested
imported_at: 2026-11-30
---

# 无算法题面：用占位符位数当约束，枚举弱口令构造式（姓名首字母+生日）

## 触发信号
- 附件（常为 zip 内单个 txt，GBK 编码）内容只有几行中文：`姓名：X` / `生日：YYYYMMDD` / `key格式为key{xxxxxxxxxx}`，**没有任何密文、脚本、算法说明**。
- 题目描述只有「得到的结果请包上外层花括号提交」。
- 团队里开始出现「找密文去解密」「爆破 zip 口令」的方向 —— 都是空转，本题没有可逆向对象。

## 步骤
1. 先按 GBK 解码题面（`raw.decode('utf-8')` 失败就换 `gbk`），`repr()` 打印，确认容器里只有这一个 txt、无加密条目、无注释（排除隐写/多层编码）。
2. **把花括号里的占位符个数当成硬约束**，数清楚：`key{xxxxxxxxxx}` → 10 位。这是本题唯一的「校验位」。
3. 枚举弱口令构造式，逐个算长度，只保留长度 == 占位符数的：
   ```python
   name, pinyin, initials, bday = '张三', 'zhangsan', 'zs', '19900315'
   cands = {
     'initials+bday': initials + bday,          # 2+8 = 10
     'pinyin+bday':   pinyin + bday,            # 8+8 = 16
     'bday+initials': bday + initials,          # 10
     'initials_bday': initials + '_' + bday,    # 11
     'pinyin':        pinyin,                   # 8
   }
   for k, v in cands.items(): print(k, len(v), v)
   ```
   常见变体顺序：姓名全拼 / 姓名首字母 / 生日 / 首字母大写 / 下划线或 `@` 分隔 / 生日取 YYMMDD 或 DDMMYYYY。
4. 位数唯一吻合的那个即答案（首字母 2 位 + 生日 8 位 = 10 位，全拼 16 位被位数直接否掉）。按题面格式 `key{...}` 写出，再按提交要求换成外层前缀。
5. 自证：`len(s) == 占位符个数` 且 `s` 只由题面给出的信息（姓名拼音 + 生日数字）拼成，不含任何自造字符。

## 证据
- 本次：zip 405 B，仅一个 55 B 的 GBK txt，`flag_bits=0`、`comment=b''`；题面 `key{xxxxxxxxxx}` 恰 10 个 x。
- `len('zs'+'19900315') == 10` 与占位符数精确相等；`len('zhangsan'+'19900315') == 16` 不等 → 全拼被位数约束排除，无需再猜。

## 坑
- **别去找密文/算法**：题面明说「无算法」，任何「解密」「爆破」方向都是浪费预算；这类题的唯一信息就是位数。
- **别忽略占位符个数**：`xxxxxxxxxx` 不是装饰，它是出题人给的校验位；先数位数再枚举，能把候选从十几个砍到 1 个。
- **全拼 vs 首字母**：中文姓名全拼通常 6–9 位，加 8 位生日必然超 10 位；位数不够时优先试首字母（2–3 位）。
- **别做拼音/哈希/大小写自造变体**：位数吻合且完全由题面信息拼成的那个就是答案，再变换只会偏离。
- **提交前缀按题目描述走**：题面写 `key{...}` 但描述要求另一个前缀时，以描述为准，别把 `key{}` 原样提交。
