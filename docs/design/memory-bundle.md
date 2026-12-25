# P1.4F 外部测量包和验收演练

[P1.4G 采样与发布治理](memory-governance.md)已完成离线演练。正式采样须经受控执行器，发布预检新增账本及独立保管的绑定摘要。

**离线演练通过，正式发布保持关闭。** 本轮没有调用模型。演练只验证数据流和阻断条件，实际质量、Token 成本、评测独立性及人员身份仍须用正式材料核验。

## 复跑演练

在 odele-ctf 目录执行。脚本使用临时目录、临时数据库和两个临时 Ed25519 密钥，退出时不保留密钥或可发布票据。

```sh
ODELE_DB=:memory: ODELE_MEMORY_MODE=auto .venv/bin/python scripts/memory_acceptance_drill.py
```

[演练报告](memory-release-sample/acceptance-drill.json)记录 120 个合成来源组和 360 次执行。A、B、C 三组分别汇总 120、120、121 条模拟回执。A 在两份配对文件中复用且仅计费一次，C 中一次重试额外计入 20 个输入 Token。无签名、单签均被拒绝，双签通过验证，回退演练通过。演练固定使用 synthetic 和 byte_estimate 标识，费用由模拟器指定。即使双签通过也返回 ready=false，保留 locked 和 provider_usage 两项阻断原因。演练脚本退出码 0 仅表示这些断言成立。

## 外部正式流程

使用[测量包工具](../../scripts/memory_bundle.py)。该工具只处理文件，不连接模型。下列变量指向外部受控环境的文件和目录。输出目录须尚不存在，登记回执位于锁定目录及测量包之外。对旧包可继续使用 [P1.4E 复算工具](../../scripts/check_memory_release.py)，缺失预登记凭据时不得追补采样时间或进入正式审批。

### 1. 评测方冻结独立测试集

准备一份 [Plan](../../backend/memory/evaluation.py) JSON，strategy 为 p1-text-v3，split 为 locked，token_source 为 provider，model 为实际返回模型。固定快照、输入、预算、超时、评分规则、标签、随机种子和重复次数。每个 input_hash 为规范化任务输入字节的 SHA-256 小写十六进制，三个组使用相同规范和原始任务，计算时不含注入的记忆。分组须沿用稳定的来源标识。

排除表为非空 JSONL，每行只含 group 和 input_hash，覆盖训练、开发、调参和历次复测数据。工具阻断跨集合来源或输入重叠、集内重复输入、无效标签、少于 100 个独立组及任一必需切片不足 10 组。语义近似和来源标识的真实性由评测人审核。

```sh
.venv/bin/python scripts/memory_bundle.py lock --plan "$PLAN_C" \
  --exclusions "$EXCLUSIONS" --output "$LOCKED"
```

输出两份计划与 lock.json。独立保存返回的 lock_hash，记为 LOCK_HASH。冻结后变更任一计划字段或排除表字节均须重新锁定。

### 2. 登记方在采样前登记

```sh
.venv/bin/python scripts/memory_bundle.py register --folder "$LOCKED" \
  --exclusions "$EXCLUSIONS" --lock-hash "$LOCK_HASH" --registry "$REGISTRY"
```

登记方核对来源和锁定摘要后，在独立、只追加的发布系统记录回执、pin、registration 及登记时间。分别把 pin 和 registration 固定为 PIN 和 RELEASE_HASH。同一轮只接受首次登记。回执以独占创建方式写入，含排除表摘要、随机挑战值和 Unix 纳秒时间。程序无法阻止人为另建登记路径，发布环境必须从受信记录读取参数，不能采信测量包自带的摘要。采样方在收到回执前不得启动执行。

### 3. 执行方收集事件

每个 case、repeat、arm 写入一行 [Observation](../../scripts/memory_bundle.py)。先用 pinned(registry_path, pin, registration) 读取回执，派发前用 start_sample 核对真实输入。以下为外部执行器的两个接入点，采样和独立判分由执行器完成。

```python
from scripts.memory_bundle import Observation, pinned, start_sample
from backend.memory.metering import parse_usage

entry = pinned(registry_path, pin, registration)
stamp = start_sample(entry, case, repeat, arm, canonical_input_bytes)

# 执行器完成该任务后，trial 为独立统计的 Trial 对象。
row = Observation(**stamp.model_dump(), trial=trial,
                  receipts=[parse_usage(response) for response in responses])
print(row.model_dump_json(), file=events, flush=True)
```

| 全局 arm | trial.arm | trial.plan_hash | 计量范围 |
| --- | --- | --- | --- |
| A | A | 登记输出 plan_hashes.B | 关闭经验，执行一次 |
| B | B | plan_hashes.B | v2 |
| C | B | plan_hashes.C | v3 |

repeat 从 0 开始。responses 按实际调用顺序包含所有节点、重试及已计费失败。parse_usage 适配 P1.4E 中的服务响应格式，其他提供方须映射至同一 [Usage](../../backend/memory/metering.py) 契约。只保存响应 ID 摘要、模型及用量。调用次数、输入与输出总额必须与独立的 Trial 汇总相符。缺失回执会阻断验收，不用估算值补齐。

### 4. 打包与复核

```sh
.venv/bin/python scripts/memory_bundle.py pack --folder "$LOCKED" \
  --registry "$REGISTRY" --pin "$PIN" --observations "$EVENTS" --output "$BUNDLE"
.venv/bin/python scripts/memory_bundle.py verify --folder "$BUNDLE" \
  --registry "$REGISTRY" --pin "$PIN"
```

包内为 plan-B.json、plan-C.json、trials-B.jsonl、trials-C.jsonl、usage.jsonl、timing.jsonl。时间记录必须逐项覆盖三组，晚于登记且不晚于核验时间。执行器和登记方应保持时钟同步。结构、时间或账本不符时不发布半成品。结构完整但指标未过线的包保留供复盘，命令退出码为 2。时间和挑战值能查出不一致，不能单独证明外部执行方没有伪造记录。评测人须独立核对封存日志和原始服务回执。

### 5. 发布方复核并双签

P1.7 正式预检还需外部逐调用账单 STATEMENT 与独立固定的 SHA-256 摘要 STATEMENT_PIN，详见[对账格式及适用范围](memory-blind.md)。

```sh
.venv/bin/python scripts/memory_release.py "$BUNDLE" --registered "$RELEASE_HASH" \
  --statement "$STATEMENT" --statement-pin "$STATEMENT_PIN" \
  --registry "$REGISTRY" --pin "$PIN" --vault "$VAULT" --binding "$BINDING" --candidate "$CANDIDATE" --backup "$BACKUP" \
  --project "$PROJECT" --release "$RELEASE_ID"
```

仅在返回 approval_required 后，按 [P1.4E 双人审批与回退手册](memory-release.md)分别签署票据。票据新增登记回执摘要、模式和时间记录文件摘要。原命令追加 `--trust "$TRUST" --votes "$VOTES"` 复核。正式放行须同时满足退出码 0 和 ready=true。部署系统固定外部公钥和撤销清单，负责确认两把密钥由不同人员控制。预检不会改变流量或默认策略。
