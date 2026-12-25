# P1.4G 正式采样准备与发布治理

**离线演练通过，未授权真实采样和生产灰度。** [演练报告](memory-release-sample/governance-drill.json)中 120 个合成来源组完成 360 次任务执行和 361 次模拟调用。模拟用量 41,120 Token，按演练费率折算 44,720,000 纳美元，低于虚构的 50,000,000 纳美元上限。真实调用及真实费用均为零。健康窗口只观察，成本越界后停止，再次打开账本仍保持停止。

```sh
ODELE_DB=:memory: ODELE_MEMORY_MODE=auto .venv/bin/python scripts/memory_acceptance_drill.py
```

## 1. 登记与凭据保管

沿用 [P1.4F 锁定和登记](memory-bundle.md)的前两步。发布方在独立、只追加的记录中固定 lock_hash、registration、pin、登记时间和本轮唯一有效的 binding。登记回执由工具独占创建为 0600，放在受控目录中。禁止使用测量包附带的信任参数。模型密钥、审批私钥由外部托管，工具不需要读取这些私钥。

采样管理员审核策略 JSON 后执行初始化。VAULT 为新的本地目录，位于计划和测量包之外。工具创建 0700 目录、0400 绑定文件和 0600 SQLite 账本，检查文件属主、权限、链接和摘要。初始化输出的 binding 固定本次随机实例、登记摘要、模型、模式、费率、额度和监控参数。可信宿主只允许使用已登记的实例，不得通过复制或重建账本重置余额。本地权限不能防止同一系统用户修改或回滚整个目录，外部保管方须保证单写、备份和防回滚。

P1.8 起，正式建账前须完成[独立采样授权](memory-readiness.md)。先生成申请，评测人和运维人核对范围并分别签署，随后使用独立保管的信任根及两行采样签名初始化。重复占用同一登记将被拒绝。

```sh
.venv/bin/python scripts/memory_sampling.py request --folder "$LOCKED" --registry "$REGISTRY" \
  --pin "$PIN" --policy "$POLICY" --vault "$VAULT" --evidence "$EVIDENCE"
```

取得授权后再执行以下命令。

```sh
.venv/bin/python scripts/memory_sampling.py init --folder "$LOCKED" --registry "$REGISTRY" \
  --pin "$PIN" --policy "$POLICY" --vault "$VAULT" --evidence "$EVIDENCE" \
  --trust "$SAMPLING_TRUST" --votes "$SAMPLING_VOTES"
.venv/bin/python scripts/memory_sampling.py status --vault "$VAULT" --binding "$BINDING"
```

[Policy](../../scripts/memory_sampling.py) 所有字段必填，没有默认付费授权。金额采用整数，1 个货币单位等于十亿个纳单位。

| 字段 | 口径 |
| --- | --- |
| currency、input_nano、output_nano | 大写三字母币种，输入和输出每 Token 的最高纳单位价格。缓存按未命中保守计费 |
| max_nano、max_tokens、max_calls | 全轮累计金额、输入加输出、实际调用次数三个独立上限，所有组和重试共享 |
| expires | Unix 秒，覆盖采样、导出和发布复核时段 |
| window_seconds、min_pairs、max_error_bps | 灰度窗口最长间隔、最少配对数、错误率上限，1 基点等于 0.01% |

演练使用 60 秒、100 对、100 基点。正式环境须根据实际流量审核参数。未配置正式费率或金额。若存在固定费用、隐藏重试或无法证明上界的额外计费，不应启用此适配器进行真实采样。真实调用前还需在提供方设置独立额度限制。

## 2. 外部执行器接入

[Runner](../../scripts/memory_sampling.py) 是同步 Python 入口。执行器和单次传输函数由受信宿主提供。[可运行的无网络适配示例](../../scripts/memory_acceptance_drill.py)使用相同接口。下面展示宿主调用顺序，其中 execute 是外部执行器回调。

```python
from scripts.memory_sampling import Ledger, Runner

ledger = Ledger(vault_path, trusted_binding)
runner = Runner(locked_dir, registry_path, ledger)
trial = runner.execute(case_id, repeat, arm, canonical_input_bytes, execute)
```

- execute(strategy, task_bytes, invoke) 接收策略和核验过的任务字节。每个节点和每次重试均使用 invoke(max_input, max_output, send)。send(model, max_input, max_output) 只能发起一次调用，须在发送前核实完整输入上界、向服务端设置硬输出限制、关闭 SDK 自动重试，并返回服务原始用量。宿主自行执行独立判分，返回 Result 中的 passed、outcome、boundary_events 和 traces。账本只持久化脱敏事件和回执摘要。
- 每个账本串行执行。重复任务、并发占用、到期、撤销、计划输入不符或任一上限不足均禁止新调用。SQLite 事务在发送前提交最坏情况预留，收到匹配的唯一回执后结算。不得绕过 invoke 直接调用提供方。工具不能限制宿主之外的请求，也无法撤回已发出的调用。
- 进程中断或执行器抛错会保留 active。已预留但无法核账时 pending 也保留，后续派发和导出均阻断。若提供方违反声明上界，账面预留可能低于实际费用，应立即核查原始账单。暂停后由管理员核实已发生费用和剩余额度，作废该轮并重新登记。没有自动清零或无回执重试入口。

P1.7 正式预检还需外部逐调用账单 STATEMENT 与独立固定的 SHA-256 摘要 STATEMENT_PIN，详见[对账格式及适用范围](memory-blind.md)。

```sh
.venv/bin/python scripts/memory_sampling.py export --vault "$VAULT" --binding "$BINDING" --output "$EVENTS"
.venv/bin/python scripts/memory_bundle.py pack --folder "$LOCKED" --registry "$REGISTRY" \
  --pin "$PIN" --observations "$EVENTS" --output "$BUNDLE"
.venv/bin/python scripts/memory_release.py "$BUNDLE" --registered "$RELEASE_HASH" \
  --statement "$STATEMENT" --statement-pin "$STATEMENT_PIN" \
  --registry "$REGISTRY" --pin "$PIN" --vault "$VAULT" --binding "$BINDING" \
  --candidate "$CANDIDATE" --backup "$BACKUP" --project "$PROJECT" --release "$RELEASE_ID"
```

预检在临时目录用账本重新打包，核对全部六个文件、三组用量、费率和总额。缺少账本时不放行。票据绑定上述结果，按 [P1.4E 双签步骤](memory-release.md)追加外部 trust 和 votes 复核。只有正式预检通过后才向路由宿主交付票据。预检本身不切换流量。

## 3. 灰度监控与回退

宿主每次路由前加载最新可信公钥与撤销清单，调用 [route](../../scripts/memory_canary.py)。传入 ledger、已签票据 ticket、trust、votes、project 和新完成的 Window。正式调用须额外传入由宿主独立核验的 acceptance，内容为入口和隔离材料摘要及 tool_free 入口标识。首次无窗口只观察，之后没有新窗口时省略 window，仍须定期检查心跳。只在 action 为 canary 时对指定单项目选择票据绑定的策略。拒绝、异常或监控不可用时关闭灰度路径。演练只返回 observe_only 或停止。宿主负责真实流量控制与停写。

窗口按 release 和 project 隔离，sequence 从 1 递增，observed 为窗口结束 Unix 秒。按同一批配对任务汇报总 Token、错误、退步、越界、失效记忆和库一致性。首次路由启动观察期，窗口缺失、过旧、乱序、样本不足、审批失效、错误超限、退步率超过 2%、Token 增幅超过 15% 或任何越界和失效记忆立即停止。越界事件应立即提交，不等待窗口结束。停止状态按发布编号持久化，后续健康窗口不能自动恢复。

遇到 freeze_and_recover，宿主立即停止读写并封存当前库。调用 recovery_copy(ledger, ticket, current, backup, output) 核验已停止票据、迁移来源和原始备份，只创建新副本。写入后返回 recovery，禁止旧读路径，保留新增数据，按 [回退手册](memory-release.md)完成待删除清理和复核。不得覆盖原库。重新灰度使用新发布编号并重新审批。

以下命令仅在需要作废整个授权时运行，撤销会阻断后续采样、导出和灰度。

```sh
.venv/bin/python scripts/memory_sampling.py revoke --vault "$VAULT" --binding "$BINDING"
```
