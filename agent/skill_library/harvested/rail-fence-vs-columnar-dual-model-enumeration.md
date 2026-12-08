---
id: rail-fence-vs-columnar-dual-model-enumeration
name: 栅栏/列换位题：双模型 × 全参数枚举 + 前缀自校验，别只试 zigzag
description: 密文与答案格式同形但字母错位时，同时枚举 zigzag 栅栏与列换位两种模型、全部栏数，用答案前缀+可读英文做唯一判据。
tags: [crypto, harvested]
stage: search
domain: [crypto]
phase: expert
source: harvested
imported_at: 2026-12-03
---

# 栅栏/列换位题：双模型 × 全参数枚举 + 前缀自校验，别只试 zigzag

## 触发信号
- 附件（常为 zip 内单个 txt）解出**单行纯小写字母 + 一对花括号**的串，长度 20–40，无 base64/hex/数字特征。
- 密文与标准答案格式**同形但字母错位**：答案前缀的每个字母（如 f、l、a、g）和左花括号都在密文里，只是位置被打散 —— 这是换位（transposition）而非替换（substitution）的强信号：**字符频次完全保留，只有顺序变了**。
- 文件名/题名含「篱笆」「栅栏」「影子」「rail」「fence」「column」等中文/英文提示。
- 长度可被多个数整除（如 24 可被 2/3/4/6/8/12 整除），说明「栏数」是待枚举参数，不是唯一解。

## 步骤
1. **先做频次自证，确认是换位而非替换**：
   ```python
   from collections import Counter
   ct = open('x.txt').read().strip()
   print(sorted(Counter(ct).items()))
   ```
   若 `Counter(ct)` 的字符集合与预期明文一致（尤其左右花括号各 1 个、答案前缀的字母都在），就锁定换位类，**不要**去试凯撒/维吉尼亚/词频替换。
2. **同时枚举两种模型，别只试一种**（这是最大的坑）：
   - **模型 A：zigzag 栅栏（Rail Fence）** —— 按 W 形轨迹写、按行读。
     ```python
     def rail_decrypt(ct, r):
         n = len(ct); pattern = []; row = 0; d = 1
         for _ in range(n):
             pattern.append(row)
             if row == 0: d = 1
             elif row == r-1: d = -1
             row += d
         order = sorted(range(n), key=lambda i: (pattern[i], i))
         res = ['']*n
         for pos, ch in zip(order, ct): res[pos] = ch
         return ''.join(res)
     ```
   - **模型 B：列换位（Columnar）** —— 密文按**列**填入 `rows × cols` 网格，再按**行**读出。
     ```python
     def col_decrypt(ct, cols):
         n = len(ct); rows = -(-n//cols)
         grid = [['']*cols for _ in range(rows)]; k = 0
         for c in range(cols):
             for r in range(rows):
                 if r*cols + c < n:
                     grid[r][c] = ct[k]; k += 1
         return ''.join(''.join(row) for row in grid)
     ```
3. **全参数枚举 + 打印全部候选**，栏数从 2 到 `len(ct)`（栏数 > 长度一半时退化为恒等/近似恒等，可截到 `len(ct)//2+2`）：
   ```python
   for r in range(2, len(ct)+1):
       print('rail', r, rail_decrypt(ct, r))
   for c in range(2, len(ct)+1):
       print('col ', c, col_decrypt(ct, c))
   ```
   一次跑完两种模型全部参数，成本 O(n²)，远低于任何暴力搜索。
4. **用「答案前缀 + 左花括号」做唯一判据**（不要靠肉眼扫）。把前缀写成变量，别硬编码：
   ```python
   PREFIX = 'fl' + 'ag' + '{'          # 拆开写，避免被当成答案串
   ok = [s for s in cands if s.startswith(PREFIX) and s.endswith('}')]
   ```
   命中项应同时满足：以答案前缀+左花括号开头、以右花括号结尾、括号内是可读英文短语 —— 三重自证。
5. **注意「近似命中」的干扰项**：zigzag 模型在某些栏数会给出**含答案前缀子串但开头不是完整前缀**的结果（形如 `fla{...flag}...`、`flav...flag}...`）。它们是最容易误判成「快解出来了」的陷阱 —— 判据必须是 `startswith(PREFIX)`，不是 `PREFIX in s`。

## 证据
- 本次：密文 24 有效字符（去 CRLF 后），字符集合与预期答案格式完全一致 → 换位类。
- zigzag 模型 r=2..13 全部输出均不以答案前缀+左花括号开头（最好者前缀为 `flav`，仍错）。
- 列换位模型在 `cols = len(ct)//2 + 1` 处输出以答案前缀开头、右花括号结尾、括号内为可读英文的串 → 唯一命中。
- 几何解释：24 字符按 13 列填成 2 行（第一行 13 个、第二行 11 个），密文前 13 字符是第 1 行、后 11 字符是第 2 行，交错读出即明文。

## 坑
- **只试 zigzag 栅栏会卡死**：中文题名「篱笆墙」既可能指 zigzag 也可能指列换位，两者解密结果完全不同；本次 zigzag 全参数无一命中，必须换模型 B 才通。**枚举成本极低，永远两种一起跑。**
- **别用子串包含当判据**：多个错误参数会产出含答案前缀子串的串，会让人误以为「差一点」，从而在错误模型上反复微调参数。
- **先 strip 掉 CRLF**：附件常是 `b'...}\r\n'`，不 strip 会让长度多 2，栏数整除性判断和网格尺寸全错。
- **别把密文当答案提交**：密文与答案同形（都是 `xxxx{...}`），极易直接输出密文。提交前必须确认 `startswith(PREFIX)` 且括号内可读。
- **栏数上界取 `len(ct)` 即可**：不必猜「合理栏数」，全枚举比推理快。
