# 生产库切换到 P1 记忆系统 · 操作手册

**状态**：可执行 runbook（不是验收结论）。本文件把「真实控制台切到 P1 记忆」的步骤、命令、对账项和回退写成可照做的清单。R3–R5 的接线代码已就绪，但生产库仍是 legacy（`~/.odele-ctf/sessions.db`，`mode=legacy`，无 P1 表），切换前不会自动迁移。

前置阅读：[迁移演练](memory-engineering.md) · [R1/R2 验收](memory-r1-r2.md) · [交接](memory-p1-handoff.md) · [续做计划](memory-r3-r6.md)。

## 0. 预备

- **切换是发布动作**：真实供应商、采样授权、费用上限、回退条件需先拍板（R6）。
- 备份/候选文件都含敏感配置（tokens、模型 key），**放仓库外**、目录 0700、文件 0600。
- 全程在**维护窗口**内：停止后端、后台 autosolve、导入脚本和 worker，避免切换期间写入。
- 生产库路径：默认 `~/.odele-ctf/sessions.db`；若用了 `ODELE_DB` 则替换成实际路径（下文用 `<PROD>` 表示）。

确认当前状态：

```sh
.venv/bin/python -c "from backend.memory.switch import mode; import sqlite3; \
  print(mode(sqlite3.connect('<PROD>')))"   # 应为 legacy
```

## 1. 完整演练（先干跑，不碰生产库）

`memory_copy_audit.py` 用 SQLite 在线备份生成一致原件，在副本上做迁移 + 对账 + 回退演练：

```sh
OUT=~/odele-cutover-rehearsal   # 仓库外，父目录须存在、目标须不存在
.venv/bin/python scripts/memory_copy_audit.py --source <PROD> --output "$OUT"
```

**通过判据**（脚本退出 0 且打印的结果里）：

- `rehearsal == ok`、`rollback == legacy`；
- 候选库 `mode == p1`、`schema_migrations.version == 1`；
- 逐表对账：`sessions` / `memories` / `lessons` / `folders` / `failed_challenges` / `settings` 六张旧表的**行数与内容摘要**一致（具体行数以本次 inventory 输出为准，不要照抄历史数字——数据会变）；
- 迁移后无写入 → 回退到原库，逻辑摘要一致。

演练通过后才进入正式迁移。若演练失败，先修脚本/数据，不要继续。

## 2. 正式迁移：生成候选副本

```sh
CAND=~/odele-cutover-candidate.db   # 仓库外，目标须不存在
.venv/bin/python scripts/migrate_memory.py --source <PROD> --drill --output "$CAND"
```

**通过判据**：退出 0；`mode == p1`；`--drill` 的「中断后重跑」结果 `repeat == ok`；旧行均登记为 quarantined、`pending` 候选为 0。

再次只读对账（可选，确认候选库）：

```sh
.venv/bin/python scripts/migrate_memory.py --source "$CAND" --inventory-only
```

## 3. 切换

1. 停后端（`uvicorn`/`python -m backend.app`）与前端（`npm run dev`）。确认没有 worker 子进程存活。
2. **备份原库**（在步骤 1 的演练产物里已有 `original.db`，但正式切换前再取一份最新的一致在线备份）：

   ```sh
   sqlite3 '<PROD>' ".backup '$HOME/odele-cutover-final-backup.db'"
   chmod 600 "$HOME/odele-cutover-final-backup.db"
   ```

   （SQLite 的 `.backup` 是等价于脚本内部 `backup(readonly(...))` 的一致在线备份。）
3. 换库（二选一）：
   - **原地替换（推荐，路径不变）**：

     ```sh
     mv <PROD> <PROD>.legacy        # 原库保留为旁车备份
     cp "$CAND" <PROD>              # 候选由脚本以 0600 硬链接发布
     chmod 600 <PROD>               # 兜底确保权限
     ```

   - **指向候选（不动原库）**：后端环境设 `ODELE_DB=$CAND` 再启动；代价是路径变了，其它读 `DEFAULT_PATH` 的地方要跟着指。
4. 启动后端。后端启动**不自动迁移**，`Manager.__init__` 会 `mode(self._db)` 自动识别 p1；默认 `ODELE_MEMORY_MODE=auto` 即可。

## 4. 验证切换成功

- `GET /api/memory/status` → `mode == "p1"`、`api_version == 1`、`unassigned`/隔离计数正确。
- 前端 `/memory` 显示 P1 管理页（项目标签 + 待审核候选 + 隔离的旧 lessons/memories 计数），不再退回 legacy 页。
- 旧 `GET /api/memory/lessons` 只投影「已审核映射、有效期内、有有效证据」的条目（旧 158 条不会原样出现）。
- 跑一道真实题：session 的 run 用 `SOLVE_STEPS`/角色 kind 步骤，`session_progress` 显示步骤状态，`/memory` 出现收割候选。

## 5. 回退

### 5.1 无新写入（切换后立刻回退）

```sh
.venv/bin/python scripts/migrate_memory.py \
  --source <PROD> --recover-from ~/odele-cutover-final-backup.db \
  --output ~/odele-rollback.db
```

校验 `mode(~/odele-rollback.db) == legacy` 后，用它替换 `<PROD>` 重启。

### 5.2 已有新写入（保留 P1 数据，降级 recovery）

不要用旧库覆盖。当前库保留 P1 全量（含新增/撤销/删除/待清理），以 `ODELE_MEMORY_MODE=recovery` 重启——管理页/运行进度/清理可用，兼容列表为空，节点召回与提案停用。完成清理、对账后：

```sh
.venv/bin/python scripts/migrate_memory.py \
  --source <PROD> --resume-p1 --output ~/odele-resumed.db
```

校验后换回 `~/odele-resumed.db` 重启。

## 6. 红线（违反即失败）

- 不得在运行中的库上**原地**迁移；不得用旧备份覆盖已有新写入的库。
- 不得提交 `.env` / 数据库文件 / 备份进仓库。
- 旧 `memories`/`lessons` 只登记为 quarantined，不自动转长期记忆；count/success/last_seen 只作旧统计。
- 未对账、未验证候选副本前，不切换流量。
