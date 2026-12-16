---
id: pwn-method
name: expert-pwn 技能包
description: 角色专属方法与资料，按需检索使用。
tags: [method, pwn]
stage: brief
domain: [pwn]
phase: expert
---

# expert-pwn 技能包

**一句话**：角色专属方法与资料，按需检索使用。

## 打远程靶机的第一原则

- 远程地址平台已给 / 任务文本已写，就先用 `send_input` 或 `remote(host, port, ssl=...)` 实连读 banner，再谈利用；别去 `os.environ` / `.odele-ctf/sessions.db` 找 HOST/PORT——那里没有，只会让你误判成「没有靶机信息」。
- 静态分析（objdump/readelf/ROPgadget）只做到能写第一版 exp 为止；反复复核同一批偏移是空转。
- `send_input` 工具会自动连靶机并把 flag 从远程环境带回来，优先用它而非手搓 socket；多步交互要分步 send + wait_for，别一次塞完。

## 导入记录（2026-11-27）
- arch-pwn
- format-string
- heap-exploit
- index
- kernel-exploit
- logic-vuln
- memory-corruption
- other-pwn
- stack-exploit
