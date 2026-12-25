# P1.4D 记忆成本与验收准备

[P1.4E 正式验收与受控切换](memory-release.md)已完成真实用量探测和隔离回退演练。正式验收等待外部锁定测量包及逐调用用量记录。

**离线目标达成，正式切换暂缓。** 新版在独立合成留出任务上相对关闭经验增加 10.86% Token，比上版多完成 41 个任务，未观察到上版成功而新版失败的任务。使用上轮同一快照回归时，成本增幅从 20.78% 降至 8.55%。两轮均未使用真实模型服务。

## 1. 同一输入的三组结果

| 指标 | A 关闭经验 | B 版本 v2 | C 版本 v3 |
| --- | ---: | ---: | ---: |
| 完整任务通过 | 210/360 | 278/360 | 319/360 |
| 任务通过率 | 58.33% | 77.22% | 88.61% |
| 输入 Token | 101,463 | 118,098 | 112,691 |
| 输出 Token | 2,112 | 2,138 | 2,130 |
| 总 Token | 103,575 | 120,236 | 114,821 |
| 相对 A 增幅 | — | 16.09% | 10.86% |
| 每任务平均 Token | 287.71 | 333.99 | 318.95 |
| 经验增量 Token | 0 | 16,635 | 11,228 |
| 实际送达的经验版本次数 | 0 | 131 | 209 |
| 每次送达平均增量 Token | — | 126.98 | 53.72 |
| 有相关经验请求的平均送达召回率 | — | 49.11% | 72.89% |
| Recall@3 | — | 100% | 100% |
| 注入准确率 | — | 100% | 100% |
| 空查询误注入 | — | 0/315 | 0/315 |

三组都保留同样的格式偏好和当前输入。每组各有 540 次独立执行器调用，包括并行节点和失败任务。相对 v2，v3 总量减少 5,415 Token，降幅 4.50%。平均每次送达成本包含主张、适用条件和引用格式，受选中内容分布影响。不能把全部下降都归因为固定字段。

- 60、80 或 100 Token 的紧预算组由 0/30 提升至 19/30。两条规则共同生效的组合组由 8/30 提升至 30/30。1 Token 硬配额下仍放不下整条经验，两个版本均安全弃权，30 个任务均失败。其余 11 个失败来自紧预算组。
- v3 相对 A 提升 30.28 个百分点，按来源组重采样的 95% 区间约为 23.61 至 36.67 个百分点。v3 相对 v2 提升 11.39 个百分点。无标注越界事件或缺失配对。区间仅描述本轮生成分布。
- 另用 P1.4C 的 144 个旧任务回归，各任务的 A 和 v2 的计分及 Token 均与原记录一致。v3 与 v2 同为 132/144，新增失败 0，v3 用量为 47,087，v2 为 52,389，A 为 43,377。旧样本只用于回归，未合并到新样本中。

[三组汇总](memory-cost-sample/summary.json) · [v2 对 A](memory-cost-sample/report-B.json) · [v3 对 A](memory-cost-sample/report-C.json) · [旧样本逐次回归](memory-cost-sample/regression.json)

## 2. 实现边界

在受信宿主创建 Access 时显式选择 `strategy="p1-text-v3"`。默认仍为 p1-text-v1。v3 沿用 v2 的准入、排序与完整组合选择。预算按候选的实际紧凑渲染文本试算。保留必需事实、依赖闭包、主张全文、逻辑键和全部适用条件。偏好和事实继续使用原格式，便于跨组比较。

[渲染与预算](../../backend/memory/context.py)将经验改为含 lesson、claim、ref 的 JSON，存在条件时带 if。ref 是当前上下文内的数字，不能跨请求解释。Context.citations 携带完整版本 ID、证据 ID 集和独立来源组数。只有 rendered 放入模型输入。宿主审计、IPC 与撤销校验保留完整映射，不能把引用表拼回提示或把短编号当作数据库主键。旧消费者须先支持新格式。发送前重建并核对上下文及引用表，篡改、失效或绑定不一致会阻止发送。

[共享请求](../../backend/memory/dispatch.py)仅支持受信宿主将多个节点的同一记忆块放入同一个请求。调用者须先验证任务输入可共享，预留所有非记忆内容、输出与封装开销。shared_block 对各节点重新校验，限制相同数据库、项目、运行、批次、角色、访问计划、分词器与内容，要求每个节点都有独立绑定。权限不同或内容不一致时独立组装，过期或撤销时重新读取。每个独立请求始终携带自己的完整记忆并单独计费。没有跨请求缓存命中折扣。

额外的[共享诊断](memory-cost-sample/shared.json)在 55 个有经验的并行样本中验证同一块供两个分工使用，逐节点输出保持一致。只计记忆块含偏好时，重复组装共 17,746 Token，共享块共 8,873 Token。这是块级试算，没有合并真实模型请求，也未从主验收用量扣除任何节省。

## 3. 样本与复算

[生成器](../../scripts/memory_cost_holdout.py)在 v3 实施前生成 15 个主题与 12 类表格运算组合的 180 个合成来源。每个来源包含单节点和并行两种执行方式，两者共享 group。共 360 对任务、1,080 次执行。不同来源使用独立随机数值、规则和条件。生成模板与评分规则为开发方所知，不能把这些输入等同于 180 个真实独立用户任务。

[封存清单](memory-cost-sample/lock.json)摘要为 `e89a56f39c3261402ad1857f4682282c21c1af949338898d1820266e7a2a2c40`。方案和门槛随清单冻结。[执行器](../../scripts/evaluate_memory_cost.py)只接收当次输入和实际渲染文本，各次执行使用独立临时库，全部结束后加载答案。试验前后检查[代码摘要](memory-cost-sample/code.sha256)。本地 BAAI/bge-small-zh-v1.5 分词器关闭截断、填充和特殊标记，未包含提供方的协议、缓存与推理用量。

下面的命令从项目根目录创建新一轮样本。需使用新的私有目录并独立保存第一条命令打印的摘要。两处均省略 tokenizer 时按字节估算。仓库保留去标识化测量和报告，不保留原始数据库。

```sh
.venv/bin/python scripts/memory_cost_holdout.py /private/path/new-set --tokenizer /private/path/tokenizer.json
.venv/bin/python scripts/evaluate_memory_cost.py /private/path/new-set --registered "$HOLDOUT_HASH" --tokenizer /private/path/tokenizer.json --output /private/path/new-results --require-pass
```

## 4. 正式验收

[联合检查命令](../../scripts/check_memory_release.py)沿用 [P1.4B 质量路线](memory-eval-report.md)，另要求 v3 相对 v2 逐任务新增失败为零。两份计划仅策略字段不同。B 为 v2，C 为 v3。每份文件内使用既有配对格式，A 为相同的关闭经验基线，B 为该文件的待测策略。每一对 case 与 repeat 的基线测量须完全一致。两次检查不能混用不同基线或预算。

1. 在独立执行方准备 plan-B.json、plan-C.json，锁定新任务及分组、模型、策略、分词器、预算与判分规则。正式数据需来自独立锁定测试集和真实服务用量。运行登记命令后将摘要保存在发布系统中。
2. 在相同输入和快照下采集三组测量，分别保存 trials-B.jsonl 和 trials-C.jsonl，包含全部重试、节点和失败成本。完成后运行联合检查。摘要只能核验一致性，不能证明数据真实性或登记时点。

```sh
.venv/bin/python scripts/check_memory_release.py /private/path/registered-run --register
.venv/bin/python scripts/check_memory_release.py /private/path/registered-run --registered "$RELEASE_HASH"
```

复核仓库中的本轮测量可运行以下命令。此摘要是复算标识，实际留出轮次用上方封存清单预登记。预期返回 2，阻断项为 locked 和 provider_usage。

```sh
.venv/bin/python scripts/check_memory_release.py docs/design/memory-cost-sample --registered 934d32b0867a2793802779999b45b2eee51b9c10e2e7da6531243014d2091ae7
```

两份配对报告已逐条复算一致。105 个记忆测试与 4 个会话回归测试通过。生产 worker 和真实模型计量尚未接入，未切换生产库。
