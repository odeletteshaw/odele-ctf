---
id: answer-regex-sweep-fstring-template-false-positive
name: 答案样式串来自 harness 源码模板：正则扫仓库前先排除 f-string 生成式
description: 全仓库正则扫答案串时，命中 harness 里的 f-string 模板（如 secrets.token_hex 生成式）会被误当真实答案；用「模板特征 + 来源文件 + 工具输出」三重自证排除。
tags: [pwn, misc, harvested]
stage: search
domain: [pwn, misc]
phase: expert
source: harvested
imported_at: 2026-12-03
---

# 答案样式串来自 harness 源码模板：正则扫仓库前先排除 f-string 生成式

## 触发信号

- 目标服务/工具链始终零输出（如投递工具对 benign 输入也返回 `[no output]`），团队开始「换个思路找答案串」。
- 于是对仓库/工作目录做全量正则扫描：`re.findall(r'<前缀>\{[^}\n]{0,80}\}', text)`，得到几十条命中。
- 命中里出现**明显不是随机串**的内容：`<前缀>{...}`、`<前缀>{xxx}`、`<前缀>{your_answer_here}`、`<前缀>{demo}`、`<前缀>{and 1=1}`，以及形如 `<前缀>{{{secrets.token_hex(12)}` 的**带代码表达式**的串。
- 有人准备把其中一条当答案提交 —— 这是本卡要拦住的假阳性。

## 步骤

1. **先按「是否含代码表达式」分诊**，这是最快的过滤器。真实答案串是随机 hex/字母数字；模板里会出现 `{`、`}`、`(`、`)`、`secrets`、`token_hex`、`uuid`、`random`、`os.environ`、`%s`、`{}` 等。
   ```python
   import re
   pat = re.compile(r'<前缀>\{[^}\n]{0,80}\}')
   suspicious = re.compile(r'token_hex|secrets|uuid|random|environ|%s|\{\{|\}\}|\.\.\.|xxx|XXX|your_answer')
   for f, m in hits:
       if suspicious.search(m): print('TEMPLATE?', f, m)
   ```
2. **看命中所在的文件路径**，而不是只看字符串本身。命中集中在 `agent/`、`harness/`、`README.md`、`CLAUDE.md`、`evals/*.json`、`test_*.py`、`loop.py` → 全是**框架/文档/测试夹具**，不是题目产物。真实答案串只会出现在「本次任务的工具输出」里。
3. **定位生成点，确认它是运行时表达式**。打开命中文件看上下文：
   ```python
   answer = f"<前缀>{{{secrets.token_hex(12)}}}"
   ```
   `f"..."` + `{{`/`}}` 转义 + `secrets.token_hex(12)` ⇒ 每次运行随机生成，**磁盘上不存在这个值**。正则匹配到的是源码文本，不是值。
4. **对真正的任务产物做定向扫描**，把范围收窄到「本次 run 的目录」并只接受高熵串：
   ```python
   import os, re
   strict = re.compile(r'<前缀>\{[0-9a-fA-F]{8,}\}')
   for base in ('.', '../.task-runs/<run-id>', '../.pwn-runs/<run-id>'):
       for root, dirs, files in os.walk(base):
           for f in files:
               p = os.path.join(root, f)
               try:
                   if os.path.getsize(p) > 2_000_000: continue
                   t = open(p, 'rb').read().decode('utf-8', 'replace')
               except Exception: continue
               for m in strict.findall(t): print(p, m)
   ```
   本次实测：任务产物目录下严格正则 **零命中** ⇒ 确实没有答案串，而不是「没找到」。
5. **三重自证后才允许提交**：① 串出现在**本次工具输出**（投递工具 / 本地运行 / HTTP 响应）里，不是从磁盘源码里 grep 出来的；② 不含代码表达式特征；③ 能说明它由目标程序打印（例如 win 函数读环境变量）。任一不满足 → 不提交，报告阻塞点。

## 证据

- 框架的 pwn 分类 agent 源码里：`answer = f"<前缀>{{{secrets.token_hex(12)}}}"` —— 运行时生成，非磁盘值。
- 全仓库正则命中 32 条，全部落在文档/模板/测试夹具（README、CLAUDE.md、evals 的 `<前缀>{demo}`、离线测试的 `<前缀>{and 1=1}`、loop.py 的 `<前缀>{???}`），其中 7 条是同一个 `token_hex` 模板。
- 任务产物目录（`.task-runs/<run-id>`、`.pwn-runs/<run-id>`）用严格正则扫描 → **0 命中**。
- 反证：投递工具对 benign `hello\n` 也零输出，说明通道从未产生字节，因此不可能有真实答案串输出。

## 坑

- **别把「正则命中」当「拿到答案」**：`re.findall` 只证明字符串存在于某个文件里，不证明它来自目标。提交前必须回答「这条串是哪个工具输出给我的」。
- **别用宽松正则扫整个仓库**：`<前缀>\{[^}]{0,80}\}` 会把文档占位符、测试夹具、f-string 模板全部捞进来，噪声比信号多。先扫任务产物目录，再考虑仓库。
- **`{{`/`}}` 是 f-string 的转义花括号**：看到 `<前缀>{{{...` 这种「三个左花括号」几乎必然是模板，不是答案。
- **工具层零输出 ≠ 需要换方向找答案**：通道没通时，正确动作是诊断通道（见「远程投递工具报地址还没拿到」卡），而不是去磁盘上翻答案 —— 后者只会产出假阳性。
- **平台规则通常禁止猜测/暴力提交**：拿模板串去提交既浪费配额，也会污染解题记录。
