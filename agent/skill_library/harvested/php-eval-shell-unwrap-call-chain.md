---
id: php-eval-shell-unwrap-call-chain
name: PHP 源码"加密"去壳：按调用链由内向外递归剥 eval 解码层
description: PHP 混淆源码多为 eval(解码链) 而非真加密；按字面量所在位置的包裹函数链由内向外逐层解码，可静态还原源码，无需运行环境。
tags: [web, reverse, harvested]
stage: search
domain: [web, reverse]
phase: expert
source: harvested
imported_at: 2026-12-02
---

# PHP 源码"加密"去壳：按调用链由内向外递归剥 eval 解码层

## 触发信号
- 题面强调「源码解密」「说清源码解密原理」，或拿到一个 PHP 文件，内容形如 `<?php eval(gzinflate(base64_decode('...'))); ?>`。
- 文件里出现 `eval(` / `assert(` / `create_function(` 包裹一串长 base64/hex 字面量；或 `$_F=__FILE__` 注入块（phpjiami 特征）。
- 解出一层后结果**仍是** `eval(...)` → 多层嵌套壳，需要循环剥。

## 核心认知（先纠正方向）
PHP 所谓「源码加密」绝大多数**不是密码学加密**，而是「可逆编码 + 运行时 eval」：密文就是编码后的 PHP 代码，壳只是一行 `eval(解码链)`。因此解密 = **静态复现壳里的解码链**，不需要密钥、不需要 PHP 运行环境、不需要花钱买解密服务。只有 Zend Guard（`Zend\x00`）、ionCube（`ionCube`）、SourceGuardian（`SG16`）这类真·字节码加密才必须运行时 dump。

## 步骤
1. **先做指纹判定**，决定走静态还是运行时：
   - 静态可解：`eval(base64_decode(...))`、`eval(gzinflate(base64_decode(...)))`、`str_rot13`、`hex2bin`、`gzuncompress`、`gzdecode`。
   - 运行时才可解：`Zend\x00` 头、`<?php @Zend;`、`ionCube`、`SG16`/`sg_load` → 转 `auto_prepend_file` 钩 `eval`/`zend_compile`，或 gdb 断 `zend_eval_string` 抓入参。
2. **提取字面量，再确定包裹链**。关键：字面量是**最内层**参数，函数名在它**左边**。从字面量位置向左反复匹配 `(base64_decode|gzinflate|gzuncompress|gzdecode|str_rot13|hex2bin)\s*\(\s*$`，得到「由内向外」的链。
3. **严格按链顺序解码**：链是 `['base64_decode','gzinflate']` 时，先 base64 解码，再 inflate。inflate 的 wbits 依次试 `-15`（raw deflate，对应 `gzinflate`）、`15`（zlib，对应 `gzuncompress`）、`31`（gzip，对应 `gzdecode`）。
4. **循环剥壳**：把解出的文本当作新的 `cur` 重新执行第 2–3 步，直到没有 `eval(` 包裹。
5. **补最后一步「裸 base64」**：剥到某层时正文可能只剩一个纯 base64 串（没有 `fn('...')` 包裹），此时若整体匹配 `^[A-Za-z0-9+/=]{16,}$` 就直接 base64 解码一次，否则会停在半路。
6. **自证**：构造一个已知明文的多层壳（如 `eval(gzinflate(base64_decode(b64(rawdeflate(b64(src))))))`），跑脚本确认能还原出 `src`，再去解真实文件。

## 证据
- 构造 3 层壳 `eval(gzinflate(base64_decode('C3CxLE/0cEyP...')))`，脚本输出 `[0] chain(inner->outer) = ['base64_decode','gzinflate'] -> 40B`、`[1] bare base64 -> 28B`，最终还原 `<?php echo 'SELFTEST_OK'; ?>`。
- 构造 2 层壳（解出即为源码）同样一次通过，输出 `<?php echo 'NESTED_OK'; ?>`。
- 反证：把顺序写反（先 inflate 再 base64）时 `zlib.error: Error -3 while decompressing data: invalid code lengths set` —— 报错本身就是「顺序错了」的信号，不是「算法不对」。

## 坑
- **解码顺序必须由内向外**：`gzinflate(base64_decode(X))` 是先 base64 后 inflate。写成「先试 base64，失败再试 inflate」的暴力尝试会失败，因为 base64 解码**总是成功**（返回垃圾字节），必须靠调用链定序，不能靠「哪个能成功」。
- **`gzinflate` 用 wbits=-15**：用默认 `zlib.decompress(b)`（wbits=15）会报 `incorrect header check`，因为 PHP 的 gzinflate 是 raw deflate 无 zlib 头。
- **别只匹配最内层函数**：正则若写成 `(fn)\s*\(\s*'` 只能抓到紧贴字面量的那个函数，会漏掉外层 `gzinflate`，导致解出一层 base64 后卡住。必须从字面量位置**向左**扫描累积整条链。
- **剥完要补裸 base64 一步**：很多壳最后一层是 `eval(base64_decode(...))` 解出的纯 base64 文本，没有函数包裹，漏掉这步会以为「解不干净」。
- **`str_rot13` 在 Python 里是 `codecs.decode(s,'rot13')`**，不是 `bytes.translate`；`hex2bin` 对应 `bytes.fromhex`。
- **别把自测串当 flag**：本地构造壳时嵌入的假串（如 `SELFTEST_OK`）只用于验证脚本，绝不能当题目答案上报。
