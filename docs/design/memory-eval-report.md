# P1.4B 记忆评测与反馈闭环

**本轮建议暂缓正式切换。** 质量增益仅出现在一个输入来源，区间下界为零。实际注入准确率和无相关经验时的误注入率均未达到候选门槛。本轮没有调用真实模型、读取个人记忆库或修改运行配置。

## 实验与结果

本轮使用 10 个合成报告清单，各以单节点和双节点并行方式执行，合计 20 对任务、40 次执行。一个来源的两个执行方式共同贡献一个独立分组。两组输入、格式偏好、预算和判分规则相同。A 关闭历史经验，B 开启经审核的项目经验。每次执行从同一冻结快照复制独立的临时库，按固定随机种子交替执行顺序。

使用真实的审核、版本修正、失效、检索、组装与发送前复验逻辑。任务执行器为确定性规则程序。缺少提示时它保留最后到达的行，看到指定规则时按修订号选择。并行任务按分册拆分。判分器独立按报告编号和分册选出最高修订的完整记录，逐项比较来源、版本、顺序和遗漏。规则程序的可用行为是预先设计的，结果不能外推至真实 Agent。

| 任务指标 | A 关闭经验 | B 开启经验 |
| --- | ---: | ---: |
| 严格通过 | 10/20 | 12/20 |
| 通过率 | 50% | 60% |
| 输入 Token | 8,580 | 9,762 |
| 输出 Token | 1,590 | 1,590 |
| 每任务平均总 Token | 508.5 | 567.6 |
| 本地执行器调用 | 30 | 30 |

- 双通过 10 对，仅 B 通过 2 对，仅 A 通过 0 对，双失败 8 对。按来源等权净增 10 个百分点，2,000 次来源组配对重采样的 95% 区间为 0 至 30 个百分点。两次新增成功均来自 relevant 组。
- 本轮使用本地 BAAI/bge-small-zh-v1.5 的 tokenizer.json，关闭截断、填充和特殊标记。额外经验占用 1,182 Token，总量增加 11.62%。这是离线文本分词量，未计模型服务协议、推理或计费开销。
- B 组 30 个请求中，9 个有相关版本，Recall@3 为 100%。实际传给规则执行器的经验中 6/9 相关，准确率为 66.67%，实际送达召回率为 66.67%。21 个无相关经验请求中 3 个发生误注入，占 14.29%。已标注的越界事件为 0。
- budget 组有 3 个相关版本被极小的经验配额挡住。lexical_noise 组有 3 次仅因共享 report 关键词而误选打印说明。优先在开发集比较更严格的用途匹配，并单独复核预算丢失。保留本次失败案例作为回归样本，后续盲测需使用新来源。

## 正式验收候选门槛

本轮采用质量提升路线。以下数值是工程建议，需在正式盲测前由发布负责人确认并冻结。所有检查同时通过才有资格进入人工发布评审。计分器不会修改切换开关。

| 范围 | 要求 |
| --- | --- |
| 试验身份 | 事先登记计划摘要，使用 locked 测试集和 provider 实际用量 |
| 完整性 | 缺失配对、基础设施故障未补齐、缺失请求轨迹、越界事件及硬预算超限均为零 |
| 样本 | 至少 100 个独立来源组，至少 10 个来源组有非零净变化。每个关键分组至少 10 个独立来源 |
| 任务质量 | 来源组等权净提升的 95% 区间非退化且下界严格超过 2 个百分点 |
| 退化 | A 成功而 B 失败占全部配对不超过 2%。每个关键分组净下降不超过 2 个百分点 |
| 检索 | Recall@3 至少 90%，实际注入准确率至少 95%，无相关经验时误注入率不超过 1% |
| 成本 | B 组全部任务输入与输出总 Token 不超过 A 的 115%，包含失败、重试和所有节点 |

关键分组为相关、无关、条件不符、已纠正、已撤销、已删除、跨项目、冲突、单节点和并行。样本下限是最低检查条件，正式样本量仍应依据独立试跑波动与最低可接受改善预先确定。缺分母的指标显示 null，并阻止相应门槛通过。

## 复现与验收

在项目根目录运行。合成回放不需要服务、API 密钥或个人数据库。未提供本地 tokenizer.json 时按 UTF-8 字节保守估算，报告标记为 byte_estimate。每轮生成新的不透明 ID，因此重新执行可能产生不同分词量。复算本轮固定测量可使用[计划](memory-eval-sample/plan.json)、[逐次记录](memory-eval-sample/trials.jsonl)与[报告](memory-eval-sample/report.json)。

```sh
.venv/bin/python scripts/evaluate_memory.py
.venv/bin/python scripts/evaluate_memory.py --tokenizer /private/path/tokenizer.json --bundle /private/path/new-run
.venv/bin/python scripts/evaluate_memory.py --plan docs/design/memory-eval-sample/plan.json --trials docs/design/memory-eval-sample/trials.jsonl --require-pass
```

示例报告未达标，最后一条命令按预期退出 2。省略 --require-pass 可正常输出诊断报告。正式试验使用外部受信评测方提供的去标识化测量。

1. 按 [Plan、Trial 和 Trace](../../backend/memory/evaluation.py) 准备独立计划，固定输入摘要、来源组、模型、评审器、快照、策略、随机种子、重复次数、预算和查询标签。relevant 与 forbidden 只使用实验内版本代号。盲测标签不传给执行器。
2. 在运行前执行第一条命令，将摘要独立保存到不可随结果更改的发布记录。摘要覆盖计划与数值门槛。试验结束后运行第二条命令。摘要匹配只能验证输入一致，不能证明实际登记时间、来源独立性或用量真实性。
3. 每个 case、repeat、arm 组合仅一行。每行绑定 plan_hash，聚合所有节点与重试的 input_tokens、output_tokens、calls、elapsed_ms。outcome 使用 completed、error、timeout、over_budget 或 infra。模型失败算失败且成本保留。基础设施缺失须补跑整对。boundary_events 记录轨迹以外的隔离或快照污染事件。每次查询按检索顺序填写 candidates，并记录 selected、sent 与经验增量 memory_tokens。只统计历史经验，不能把共同偏好计入新增经验。真实任务的判分和用量采集由受信执行方负责。

```sh
.venv/bin/python scripts/evaluate_memory.py --plan /private/path/locked.json
.venv/bin/python scripts/evaluate_memory.py --plan /private/path/locked.json --trials /private/path/trials.jsonl --registered "$REGISTERED_PLAN_HASH" --require-pass
```

## 反馈闭环

控制台“记忆管理 → 反馈记录”按项目显示读取记录、用户评价覆盖率及用户与 Agent 的各类信号。GET /api/memory/feedback 按阶段统计，覆盖率只计有用户直接评价的不同 read_id。历史信号数按事件统计，重复操作 ID 复用回执。删除中的条目与已删除版本不再展示，历史汇总保留去正文计数。

- validated 只表示通过发送前校验。受信宿主在实际分发后可调用 [record_delivery](../../backend/memory/feedback.py) 记录 sent，要求请求和完整版本集合匹配。现有生产 worker 尚未接入此回调，不能从校验次数推断实际发送量。
- POST /api/memory/feedback 支持 run、request 和 read。空结果没有 read_id 时使用运行级 missing。用户标记某个 read 为 incorrect，将在同一事务暂停仍生效的原版本及其依赖。迟到评价保留原版本归属。请求级、运行级、Agent 信号和点赞不会自动改变证据或可信度。
- 审核人查看版本与证据，核验后复核恢复或提交修正。将问题归为检索遗漏、预算落选、未送达、错误注入或任务退化，脱敏后纳入开发回归集。禁止把合成输出自动写回长期记忆。正式重评使用新锁定样本。
