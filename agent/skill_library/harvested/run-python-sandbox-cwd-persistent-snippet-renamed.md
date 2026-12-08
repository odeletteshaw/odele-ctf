---
id: run-python-sandbox-cwd-persistent-snippet-renamed
name: run_python 沙箱：cwd 持久但 snippet_*.py 每次换名，别把临时脚本名当文件读
description: 带持久 workdir 的题（平台 custom 题）里，run_python 的 cwd 与产物跨调用持久，但每次调用都会生成新的 snippet_<随机>.py；把上一轮脚本名硬编码去 open() 必然 FileNotFoundError，导致多轮重复侦察。本地 benchmark 题（无 workdir）每次全新临时目录，不适用。
tags: [misc, forensics, harvested]
stage: search
domain: [misc, forensics]
phase: expert
source: harvested
imported_at: 2026-11-30
---

# run_python 沙箱：cwd 持久但 snippet_*.py 每次换名，别把临时脚本名当文件读

## 触发信号
- 执行记录里反复出现 `FileNotFoundError: ... 'snippet_88328c85.py'` / `'snippet_64e78f35.py'` / `'snippet_4147eebd.py'`，而同一轮 `os.listdir('.')` 明明列出了 `snippet_*.py`。
- 多个节点（侦察/misc/crypto）各自重新 `os.walk('.')`、重新解压 zip、重新 `afconvert` 转 wav，因为「上一轮的文件好像没了」。
- 出现 `np.save('x.npy', ...)` 报错后，下一轮又发现 `x.npy` 其实存在（或反之），于是误判为「工作目录每次调用都变」。

## 步骤
1. **先做一次最小探针，把「持久性」和「命名」两件事分开测**，不要凭报错猜：
   ```python
   import os, glob, numpy as np
   print('cwd =', os.getcwd())
   print('snippets =', glob.glob('snippet_*.py'))
   print('zip =', [f for f in os.listdir('.') if f.endswith('.zip')])
   np.save('probe_small.npy', np.zeros(10))          # 小文件
   np.save('probe_big.npy', np.zeros(1_300_000))     # ~10MB，测大文件
   ```
   再跑**第二次**调用，只打印 `os.getcwd()`、`glob.glob('snippet_*.py')`、`os.path.exists('probe_small.npy')`、`os.path.exists('probe_big.npy')`。
2. **读结论**：
   - `cwd` 两次相同、`probe_*.npy` 两次都存在 → **目录与产物是持久的**，附件、解压结果、wav、npy 都可以跨调用复用，不必重复解压/转码。
   - `snippet_*.py` 两次**文件名不同**（如 `snippet_bcb7bd30.py` → `snippet_fecdac88.py`）→ 每次调用都会新建一个随机命名的临时脚本，**上一轮的名字已不存在**。
3. **正确姿势**：需要看「上一轮写了什么」时，用 `glob.glob('snippet_*.py')` 取当前那个，或干脆不读——把要复用的逻辑写进本次代码里。要复用中间产物，直接按**自己起的固定文件名**读（`out/robo.wav`、`x.npy`），这些是持久的。
4. 附件名带 HTTP 头残留（`xxx.zip"; filename*=UTF-8''xxx.zip`）时，用 `[f for f in os.listdir('.') if f.endswith('.zip')][0]` 取，别手写路径。

## 证据
- 探针实测：两次调用 `os.getcwd()` 均为 `/private/var/folders/4j/.../ctf-custom-74rd9jns`（同一目录）；`probe_small.npy`(208B) 与 `probe_big.npy`(10400128B) 在第二次调用中 `os.path.exists` 均为 True；`out/robo.wav`、原始 zip 也都在。
- 同一探针里 `glob.glob('snippet_*.py')` 连续三次分别返回 `snippet_bcb7bd30.py`、`snippet_fecdac88.py`、`snippet_31d56c01.py` —— 目录不变、脚本名每次都换。
- 反证：`np.save` 对 10MB 数组成功（10400128 字节），说明执行记录里的 `np.save` 报错不是「磁盘/大小限制」的普遍现象，而是当时那次调用的偶发失败；不要据此得出「沙箱不能写大文件」的结论。

## 坑
- **别把 `snippet_<hash>.py` 当持久文件读**：它是本次调用的临时脚本，`open('snippet_64e78f35.py')` 在下一轮必然 `FileNotFoundError`。这是本次多轮重复侦察的直接原因。
- **别因为一次 `np.save` 报错就断定「工作目录不持久」**：先跑上面的两段探针，用 `os.getcwd()` 是否相同 + `os.path.exists` 是否 True 来判定，而不是靠报错文本推断。
- **别重复解压/重复转码**：`out/robo.wav`、解压出的 mp3 都是持久的，重复 `afconvert` 只会浪费时间并可能引入二次转码损失。
- **报错信息里的路径是临时目录**（`/var/folders/.../ctf-custom-XXXX/`），每次会话可能不同，别把它写进代码或结论里。
- 需要跨调用传递中间结果时，用**自己命名的固定文件名**（`mono.npy`、`env_ds.npy`），并在下一次调用开头 `os.path.exists` 校验一次再决定是否重算。
