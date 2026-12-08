---
id: upload-race-redherring-disprove-window-first
name: 上传竞态红鲱鱼：先证伪窗口存在，再用 PHP Warning 行号反推落盘路径
description: 上传点文案诱导做竞态抢执行时，先用「任何扩展名都 404 + unlink 报 No such file」证伪窗口存在，再用 PHP Warning 的行号/参数原文反推分支与落盘路径，避免无限加大并发。
tags: [web, harvested]
stage: search
domain: [web]
phase: expert
source: harvested
imported_at: 2026-12-04
---

# 上传竞态红鲱鱼：先证伪窗口存在，再用 PHP Warning 行号反推落盘路径

## 触发信号
- 上传点对 `.php` 返回 `Warning: unlink(uploads/x.php): No such file or directory in /var/www/html/upload_file.php on line 11`，并附文案「you are too slow, please continue to upload php」——**文案在诱导你去做高并发竞态抢执行**。
- 但实测：上传 `.txt` 也「成功」，紧接着 GET `/uploads/x.txt` 却 404；并发上传 + 并发 GET 全部 404，窗口一次都没命中。
- 同一响应里还出现第二条 Warning：`unlink(testfile.txt): No such file or directory ... on line 17`。

## 核心判断：先证伪「窗口存在」，再谈竞态
竞态的前提是「文件在某个时刻确实存在于可访问路径上」。若**任何扩展名、任何时序都取不到文件**，那窗口宽度为 0，不是「手速不够」，而是**文件根本没落在那个 URL 对应的目录**。此时应立刻切换到「落盘路径分析」，而不是加大并发。

## 步骤
1. **单发基线（必做）**：`POST` 一个 `a.txt` → 立刻 `GET /uploads/a.txt`。404 即说明 `/uploads/` 不是落点（或文件被立即删除）。
2. **读 Warning 的行号语义**：PHP Warning 会打印**函数名 + 传入的原始参数 + 绝对脚本路径 + 行号**。把同一脚本在不同输入下的 Warning 收集起来，就能反推控制流：
   - 只有 `.php` 触发 line 11 + line 17，`.txt` 两条都不触发 → 存在 `if (扩展名 == php) { unlink(...); ...; unlink('testfile.txt'); }` 分支。
   - `unlink(uploads/x.php)` 报 **No such file** → `move_uploaded_file` 的目标不是 `uploads/x.php`（否则刚写完必然存在）。这是「落盘路径 ≠ 回显路径」的直接证据。
   - `unlink(testfile.txt)` 报 **No such file** → 脚本 CWD 下没有 `testfile.txt`，即**它删的不是 web 根下那个真文件**，真文件存活。
3. **用「回显 vs 实际」交叉验证落盘位置**：回显 `uploads/<basename>` 但 GET 404 → 试 `filename="../<name>"` 后 GET `/<name>`（见「上传文件名 ../ 穿越写 web 根」卡）。
4. **直接读目标**：既然 line 17 的删除必然失败，`GET /testfile.txt` 就该 200。先试读，再考虑覆盖。
5. **只有在「文件确实短暂存在」时才上并发**：判据是至少有一次 GET 拿到 200（哪怕是空 body 或半截内容）。一次都没有 → 换方向。

## 证据
- `.php` 上传响应：`Warning: unlink(uploads/a1.php): No such file or directory in /var/www/html/upload_file.php on line 11` + `Warning: unlink(testfile.txt): No such file or directory ... on line 17`。
- `.txt` 上传响应：仅 `upload success,file in uploads/probe2.txt`，无任何 Warning；随后 `GET /uploads/probe2.txt` → 404。
- 并发/连续上传 + GET 全部 404（多轮、多扩展名 `.php/.phtml/.PHP/.php.txt`）。
- 最终 `GET /testfile.txt` → 200 返回 flag，全程未做任何竞态。

## 坑
- **文案是红鲱鱼**：`you are too slow` 这类提示会让人把「404」解释成「慢了」，从而无限加大并发。真正的判据是「有没有一次 200」，没有就不是时序问题。
- **`unlink` 的 No such file 是金矿**：它同时否证了「文件写到了那个路径」和「目标文件被删掉了」两件事，比任何并发实验都便宜。
- **别把 `Warning` 当噪音**：PHP 默认 `display_errors=On` 时，Warning 里的**行号 + 参数原文 + 绝对路径**等价于半份源码；把不同输入下的 Warning 做差集，就能画出分支结构。
- **`basename` 化回显会误导**：回显 `uploads/testfile.txt` 不代表落盘在 `uploads/`，必须用 GET 实测。
