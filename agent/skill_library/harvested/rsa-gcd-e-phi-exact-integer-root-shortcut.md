---
id: rsa-gcd-e-phi-exact-integer-root-shortcut
name: RSA gcd(e,φ)>1：先求 m^g 再判「精确整数开根」跳过单位根 CRT
description: e 与 φ 不互素时用 e'=e/g 求逆得 m^g mod n；若 integer_nthroot 精确成立则 m^g<n，直接整数开根即唯一解，无需单位根补候选+CRT。
tags: [crypto, harvested]
stage: search
domain: [crypto]
phase: expert
source: harvested
imported_at: 2026-12-03
---

# RSA gcd(e,φ)>1：先求 m^g 再判「精确整数开根」跳过单位根 CRT

## 触发信号
- 附件给出 `e, p, q, c`（或 n、c），`pow(e, -1, phi)` 直接抛 `ValueError: base is not invertible`。
- `e` 不是 65537 这类素数，而是**合数**（例如 `e = 3 × 34543`），且 `gcd(e, p-1) > 1` 或 `gcd(e, q-1) > 1`。
- 明文是短消息（几十字节），而 n 是 1024/2048 bit —— 明文远小于模数，这是「m^g < n」能成立的前提。

## 步骤
1. 抽参数并算退化程度（**别做全分解**，见坑）：
   ```python
   import re, math, sympy
   e, p, q, c = map(int, re.findall(r'\d+', open(fn).read()))
   n, phi = p*q, (p-1)*(q-1)
   g = math.gcd(e, phi)                 # 候选数 = g
   ep = e // g
   assert math.gcd(ep, phi) == 1        # 必须成立，否则继续剥因子
   ```
2. 用 `e' = e/g` 求逆，得到明文的 g 次幂：
   ```python
   dp = pow(ep, -1, phi)
   mg = pow(c, dp, n)                   # == m^g mod n
   ```
3. **关键判据：先看 mg 的 bit 长度，再决定要不要补单位根**：
   ```python
   print(mg.bit_length(), n.bit_length())
   r = int(sympy.integer_nthroot(mg, g)[0])
   if r**g == mg:                       # 精确成立 ⇒ m^g < n，唯一解
       m = r
   else:                                # 否则才走分模开根 + 单位根 + CRT
       ...
   ```
   `mg.bit_length()` 明显小于 `n.bit_length()`（例如 909 vs 1024）就是「m^g 未回绕」的强信号；`r**g == mg` 是硬证据。
4. 自证（必做）：`pow(m, e, n) == c`，再 `m.to_bytes((m.bit_length()+7)//8,'big')` 看是否可读 ASCII / 期望前缀。
5. 仅当第 3 步不精确时，才做完整版：`p ≡ 1 mod g` 侧用 `sympy.ntheory.residue_ntheory.nthroot_mod(mg % p, g, p, all_roots=True)` 拿 g 个根，`q ≡ 2 mod g` 侧唯一，CRT 组合 g 个候选筛前缀。

## 证据
- 本次：`e` 为 `3 × 34543`，`gcd(e,φ)=3`，`gcd(e/3,φ)=1`；`mg = c^{d'} mod n` 为 909 bit（n 为 1024 bit）；`integer_nthroot(mg,3)` 得 r 且 `r**3 == mg` 精确成立；`pow(r,e,n)==c` 往返一致；`r.to_bytes` 直接是可读 ASCII 明文。
- 反证：`c` 本身不是完全 e 次幂（小 e 开方攻击不适用），`|p−q|` 为 510 bit（Fermat 不适用）——说明必须走「先降 e 再开根」这条路，而不是别的捷径。
- 结构自洽：`gcd(e,p−1)=3 ⇒ p≡1 mod 3`，`gcd(e,q−1)=1 ⇒ q≡2 mod 3`，与实测 `p%3=1, q%3=2` 一致，可用于交叉验证 g 的取值。

## 坑
- **别一上来就写单位根 + CRT**：按教科书推演出「p 侧 3 根、q 侧 1 根、3 组 CRT 筛前缀」，数学正确但完全多余。明文短于模数时 `m^g < n`，整数开根唯一，CRT 分支永远走不到。先花一行代码判 `r**g == mg`。
- **别对 e 直接开根**：`c` 不是完全 e 次幂（e 是合数且大），必须先用 `e' = e/g` 把指数降到与 φ 互素，才能用 `pow(c, d', n)` 拿到 `m^g`。
- **侦察阶段别 `sympy.factorint(p-1)`**：512 bit 的 p−1 全分解会触发沙箱 15s 超时（本次实测 `exit -24`）。判断「3 是否整除 p−1」只需 `(p-1) % 3 == 0` 或小素数试除。
- **`g` 可能不是素数**：若 `gcd(e,φ)` 是 4、9 之类，`integer_nthroot(mg, g)` 仍可用，但 `nthroot_mod` 的候选数会变成 g 个，筛候选成本上升——优先赌「精确开根」。
- **`mg` 的 bit 长度只是启发式**：`mg.bit_length() < n.bit_length()` 不保证 `m^g < n`（可能回绕后恰好变小），唯一硬判据是 `r**g == mg`。
