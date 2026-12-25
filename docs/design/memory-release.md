# P1.4E 正式验收与受控切换

[P1.4G 采样与发布治理](memory-governance.md)已完成离线演练。正式采样须经受控执行器，发布预检新增账本及独立保管的绑定摘要。

[P1.4F 外部测量包及全流程演练](memory-bundle.md)已完成离线验证。正式发布新增外部登记回执、独立固定的回执摘要及 timing.jsonl 要求。

**本轮暂缓切换。** 真实探测已用完授权的三次调用。尚无外部独立锁定测量包和事先登记的摘要，无法判断正式任务通过率、质量增益和成本增幅。未签发审批，未修改默认策略或生产数据。

## 1. 服务商用量探测

[探测程序](../../scripts/probe_memory_usage.py)用临时数据库和真实召回、组装路径处理同一道水果加法题，每组一次。请求模型为 deepseek-chat，服务返回 deepseek-flash。三次均答对，缓存命中均为 0。[脱敏记录](memory-release-sample/probe.jsonl)仅保存组别、正确性、模型、响应 ID 的 SHA-256 和用量。

| 组别 | 输入 | 输出 | 总 Token | 相对 A |
| --- | ---: | ---: | ---: | ---: |
| A 关闭经验 | 29 | 1 | 30 | 基线 |
| B v2 | 113 | 1 | 114 | +280.0% |
| C v3 | 57 | 1 | 58 | +93.3% |

合计 202 Token。C 比 B 减少 49.1%，在这道短题上仍超过 15% 的增幅上限。此题无需记忆即可完成，仅用于核对服务用量口径，不计入正式任务。P1.4D 的 180 组、360 个配对样本复算仍因 locked 和 provider_usage 被阻断。

## 2. 外部测量包

独立评测方在采样前封存未参与开发、调参或先前复测的任务和判分规则。保留分组来源、去重记录、封存时间、执行版本、快照与原始服务回执，供评测审批人核对。使用 [Plan 和 Trial](../../backend/memory/evaluation.py) 格式。登记后不得用本轮结果重选任务或更改门槛。

1. 准备 plan-B.json 和 plan-C.json。仅 strategy 不同，分别为 p1-text-v2 和 p1-text-v3。指定 split 为 locked、token_source 为 provider、model 为服务返回的实际模型。下方第一条命令仅计算计划摘要，正式登记须使用 P1.4F 的 register 命令。已有测量只能使用采样前登记的摘要。
2. 外部执行方提交 trials-B.jsonl、trials-C.jsonl。每份内 A 表示相同基线，B 表示该文件中的待测策略。基线只执行一次，除 plan_hash 外两份基线必须一致。保留超时、错误和全部节点重试。
3. 提交 usage.jsonl。每个实际调用一行 [Call](../../backend/memory/metering.py)。registration 为联合登记摘要，case 和 repeat 对应 Trial，arm 使用全局 A、B、C，call 在每个三元组内从 0 连续编号。usage 包含 model、receipt、input_tokens、output_tokens、total_tokens，可附 cached_input。receipt 为服务响应 ID 的 UTF-8 字节的 SHA-256 小写十六进制。缓存命中包含在输入中。缺少回执、重用回执或逐任务汇总不符均阻断。不提交密钥、原始问答或记忆正文。
4. 发布方执行第二条命令。comparisons 中 A_vs_C 的 pass_B 代表 C 的通过率。provider_totals 只计一次 A。回执摘要可检查重复和一致性，真实性、隔离性和预登记时间仍依赖独立保管的原始证据。

```sh
.venv/bin/python scripts/check_memory_release.py "$BUNDLE" --register
.venv/bin/python scripts/check_memory_release.py "$BUNDLE" --registered "$RELEASE_HASH"
```

正式门槛沿用 [P1.4B](memory-eval-report.md) 和 [P1.4D](memory-cost.md)。至少 100 个独立组，每个必需切片至少 10 组，至少 10 组有差异。C 对 A 的分组通过率增益 95% 区间须有宽度且下界大于 2 个百分点，配对退步率不超过 2%，各切片下降不超过 2 个百分点。Recall@3 至少 90%，精确率至少 95%，空请求误注入率至多 1%。缺测和边界违规均为零。C 对 B 无新增失败，C 的总输入加总输出不超过 A 的 1.15 倍。

## 3. 双人审批与单项目预检

在受控发布环境固定可信公钥、撤销清单、登记摘要和待部署构建。禁止测量包提供信任根。候选库停写且无运行任务或待清理删除，备份为本次迁移前的原始库。仅传入隔离副本。[预检](../../scripts/memory_release.py)会对账、核对原始备份、在临时目录执行候选库回退与故障演练，复核输入在检查期间未变。

P1.7 正式预检还需外部逐调用账单 STATEMENT 与独立固定的 SHA-256 摘要 STATEMENT_PIN，详见[对账格式及适用范围](memory-blind.md)。

```sh
.venv/bin/python scripts/memory_release.py "$BUNDLE" --registered "$RELEASE_HASH" \
  --statement "$STATEMENT" --statement-pin "$STATEMENT_PIN" \
  --registry "$REGISTRY" --pin "$PIN" --vault "$VAULT" --binding "$BINDING" --candidate "$CANDIDATE" --backup "$BACKUP" --project "$PROJECT" --release "$RELEASE_ID"
```

首次返回 approval_required 和票据摘要时，评测人核验独立性、真实用量、评分及代码对应关系，运维人核验项目范围、构建、备份、恢复路径及停写窗口。两人各自使用外部保管的 Ed25519 私钥签署 [Vote.payload()](../../backend/memory/release.py)。票据绑定单项目、版本、数据、测量包、代码摘要和演练结果。任一变更须重审。

- trust 文件为 JSON 对象，evaluator 和 operator 为两个不同的 32 字节公钥的小写十六进制，revoked 为撤销的发布编号数组。由部署方在测量目录外只读提供。
- votes 为两行 JSON，各含 role、release、digest、decision、issued、expires、signature。角色对应公钥名。时间用 Unix 秒，有效期最多 24 小时。签名输入为前缀 `memory-canary-v1\n` 加去除 signature 后的紧凑、键排序 JSON，编码 UTF-8，签名转小写十六进制。两票均为 approve 方可通过。
- 在同一命令追加 `--trust "$TRUST" --votes "$VOTES"`。只有退出码 0 且 ready 为真才允许发布方在指定项目显式选择票据绑定的策略。退出码 2 阻断。私钥不进入应用。预检没有修改流量或强制拦截宿主直接配置的能力，部署系统须固定命令参数和可信文件，并在实际切换前重新执行。不会自动扩大范围。

## 4. 异常回退

[隔离演练结果](memory-release-sample/rollback.json)显示写入前可恢复原始库。写入后故障注入使删除清理事务回滚，待处理任务阻止提前发布。恢复副本保留了新增偏好、撤销状态与删除任务。补清理后核对一个删除标记，原库摘要未变。耗时仅代表临时小库。复跑无需模型调用。

```sh
ODELE_DB=:memory: .venv/bin/python scripts/memory_rollback_drill.py
```

灰度期间遇到越界、失效记忆回流、对账失败或审批撤销立即停用该项目的新策略。监测配对质量、错误及全量输入输出，超出上述门槛暂停扩量。仅策略异常可先恢复宿主原策略。需要数据库回退时先停写，封存当前库和日志，输出必须为新路径。

```sh
.venv/bin/python scripts/migrate_memory.py --source "$CURRENT" --recover-from "$BACKUP" --output "$RESTORED"
```

仅返回 legacy 时可使用验证过的旧库。返回 recovery 时保持旧读路径关闭，先在恢复副本完成待删除清理并对账，随后执行下方命令。禁止用旧备份覆盖写入后的状态。重新灰度须重新预检和审批。

```sh
.venv/bin/python scripts/migrate_memory.py --source "$RESTORED" --resume-p1 --output "$VERIFIED"
```
