# P1.7 盲测、用量对账与受控灰度

**P1.7-rc1 已完成模拟演练。正式发布保持关闭。** 本轮真实调用、真实 Token 和真实费用授权均为零。未读取生产库，未启用真实路由。演练使用临时角色密钥，不产生可交付的正式审批。

## 结果与适用范围

[结果报告](memory-blind-sample/results/report.json) 和 [逐调用账单](memory-blind-sample/results/charges.jsonl) 对应新生成的 132 组业务仿真。复用 P1.6C 四类业务模板，排除 1,690 条历史记录，包括前两套样本。上一轮保留集只读取计划指纹用于排除，未评分、未采样。

| 策略 | 整组完成 | 总 Token |
| --- | ---: | ---: |
| A 关闭记忆 | 72/132 | 168,927 |
| B p1-text-v3 | 132/132 | 208,334 |
| C p1-text-v4 | 132/132 | 180,728 |

C 比 A 多通过 60 组，未出现新增失败。整体 Token 增幅 6.99%，两条规则联合注入 7.27%，四节点批次 11.64%，16 轮累计状态 10.18%。294 次正查询送达 792 条相关版本，Recall@3 与精确率均为 100%。258 次联合注入全部送齐，108 次空查询没有误注入。规则模拟器和本地分词器只能验证本轮任务与计量链路。模板、生成器及本机文件权限共享，长会话仅传递累计值，不能外推到真实业务、完整历史或外部独立盲测。

## 采样与权限

1. [准备工具](../../scripts/memory_blind.py) 先冻结快照、规范输入、答案、计划、排除集、登记回执、预算及构建。按组与输入摘要去重，采样前单独保存清单摘要。开始标记通过独占创建写入，同一目录中断后禁止重新采样。该文件不提供跨目录或跨机器的防重放保证。
2. 宿主随机安排三臂，按任务恢复独立数据库，控制授权与费用预留。通过 [task_worker](../../backend/memory/task_worker.py) 进入 [worker_main](../../backend/worker.py) 的受信无工具分支。该分支拒绝混用普通任务参数与偏好审核。子进程经私有通道接收节点授权、查询、当前提示和预算，使用 MemoryClient 并发召回，发送前检查节点上下文和本次许可。模型只看序列化请求，未显式提供答案、场景或策略标记。模型可能由提示中的记忆格式推断策略。
3. 独立评分子进程按匿名编号与预先固定的答案进行严格 JSON 比对，收不到策略、模型名和召回记录。执行器和评分端是同一主机上的受信代码，进程分离未提供操作系统级的文件隔离。正式采样仍需独立保管人、分权运行环境与外部登记，禁止将此包改标为正式测量。
4. 接入范围到宿主显式调用的无工具 Worker。线上普通会话、带工具执行、真实供应商适配与流量调度未启用。正式上线前须分别验证实际入口的调用覆盖与隔离。

## 供应商对账与审批

模拟供应商在返回响应前另写账单。执行端从响应提取用量，在预留范围内结算。三臂共 1,206 笔，557,989 Token，模拟 0.605998 USD，未决调用为零。模拟上限为 1,206 笔、600 万 Token、12 USD，费用按每输入和输出 Token 分别 1,000 和 2,000 纳美元计算。两份记录同源于模拟器，尚无真实供应商对账证据。

正式预检新增 `--statement "$STATEMENT" --statement-pin "$STATEMENT_PIN"`。导出文件必须位于测量包外，摘要应由独立保管方通过可信渠道提供。每行采用 [Charge](../../backend/memory/metering.py) 格式，含 usage、currency、nano。按响应 ID 的 SHA-256 唯一匹配，核对模型、输入、输出、总量、缓存命中、币种和金额。乱序允许，重复、缺失、多收、字段漂移、超额或摘要错误均不放行。当前只支持固定输入输出单价；遇到缓存差价、折扣、分档或汇率差异时需先扩展并冻结计价规则。摘要可校验文件内容，供应商来源仍须外部核实。

预检把账单摘要和总额写入双签票据。正式路由再核对构建与账单存在性。演练中无签、单签均被拒绝，双签通过后仍为 drill_only。缺少正式独立锁定集及真实用量，当前门禁为 locked、provider_usage。

## 灰度与回退

由本轮完整 A/C 配对记录构造一个离线窗口，132 对，退步、错误、越界和无效注入均为零。健康窗口仅观察。将下一窗口成本提高至 15% 上限以上一个 Token，结果为 stop，重开账本后仍停用。另一张独立演练票据注入数据库不一致，路由返回 freeze_and_recover。在临时库中保留迁移后新增的会话，生成独立恢复副本，通过完整性与外键检查。未对生产库执行停写或替换。

实际灰度须按[治理手册](memory-governance.md)由宿主持续提交窗口并执行停写。多项目放量、生产心跳采集和真实供应商故障仍需在独立授权后验证。

## 复核

[冻结清单](memory-blind-sample/frozen/manifest.json) 的 SHA-256 为 `fb1d906a6430a8ce70648c0b15397b0d8fc5b1a79908047ce50984d5e8781d2c`。构建为 `6c6700ffb05bbc432fe100ac12038fa00ad2a33c967d4413870eca6d2bf07aee`，报告摘要为 `a1a0cb148d855332fd076616df075b3a2ffa7548bbb87de21dd8a650322ade6b`。P1.6C 的源码摘要仍指向其原版本，在本次新构建上应拒绝旧版实时核验。

```sh
export ODELE_DB=:memory: ODELE_MEMORY_MODE=auto HF_HUB_OFFLINE=1
.venv/bin/python scripts/memory_blind.py check docs/design/memory-blind-sample/frozen --seal fb1d906a6430a8ce70648c0b15397b0d8fc5b1a79908047ce50984d5e8781d2c
.venv/bin/python -m unittest discover -s backend/memory -t . -q
.venv/bin/python -m unittest backend.test_reviews backend.test_worker_runtime backend.test_session_keys -q
```

新一轮离线演练使用空目录，TOKENIZER 指向已在本地准备的 tokenizer.json。先在外部记录 prepare 输出的摘要，再将该值传给 run。禁止重置已开始的目录或只保留成功批次。

```sh
.venv/bin/python scripts/memory_blind.py prepare "$NEW_SET" --tokenizer "$TOKENIZER"
.venv/bin/python scripts/memory_blind.py run "$NEW_SET" --tokenizer "$TOKENIZER" --seal "$SEAL" --output "$NEW_RESULTS"
```
