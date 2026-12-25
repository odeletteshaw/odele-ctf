# P1.8 上线前收敛

**P1.8-rc1 的模拟演练已完成，正式发布暂缓。** 真实调用、真实 Token 和费用上限均为零。未启用生产路由、接入真实模型或修改生产库。

## 结果

[冻结清单](memory-readiness-sample/frozen/manifest.json) 固定新样本、登记、预算和构建。排除 1,822 条历史记录后生成 132 组仿真业务，保持四个领域、11 种场景和 A/B/C 随机顺序。执行与评分分进程，重复使用原业务规则和本地分词器。完整数据见[演练报告](memory-readiness-sample/results/report.json)。

| 组别 | 任务完成 | Token |
| --- | ---: | ---: |
| 关闭记忆 A | 72/132 | 169,370 |
| v3 对照 B | 132/132 | 208,775 |
| v4 候选 C | 132/132 | 181,169 |

C 对 A 增幅 6.97%，两条联合规则 7.29%，四节点 11.18%，16 轮累计状态 10.33%。294 次正查询送达 792 条相关版本，联合注入 258/258，108 次空查询无误注入。共 1,206 笔、559,314 Token，虚拟金额 0.607448 USD，待结算为零。演练额度为 1,206 笔、600 万 Token、虚拟 12 USD。模拟器按规则输出，数值不能预测真实模型效果和账单。

## 入口覆盖与隔离

[入口检查](../../scripts/memory_readiness.py) 核对宿主源码中已知的 Worker 创建和会话启动调用点。新增、丢失或重复命中的调用点会中断准备。静态匹配范围限于已识别的调用形式，别名、动态分派和其他服务需要单独复核。

| 路径 | 检查结果 | 灰度范围 |
| --- | --- | --- |
| Manager 新建、待启动、Session.start | 3 处普通调用 | 排除 |
| Controller 手工、自动、追加指导、重试 | 4 处普通调用 | 排除 |
| 偏好审核 | 单独的受信入口，子进程回归验证 | 排除 |
| 无工具业务 Worker | 受信宿主提交，真实子进程与 MemoryClient 执行仿真 | 唯一候选入口 |

普通模型配置延迟到普通任务分支导入。临时环境只复制构建清单中的代码、冻结数据和本地分词器，使用 Python -I、独立 HOME 和临时目录、最小环境变量和内存数据库默认值。不复制 .env、普通 Agent 包、生产库或文档目录。Python 审计钩子拒绝互联网套接字及子进程直接打开数据集和宿主临时目录。启动探针验证这些拒绝行为。评分端经进程参数接收答案，Worker 只按轮获取提示和授权。

同机进程共享操作系统身份、解释器依赖和文件系统。Python 钩子不保证隔离原生代码或恶意进程。正式验收须另行取得独立运行身份、受限挂载、出口白名单、答案保管与不可回滚登记的证据。仿真环境的 os_sandbox_attested 为 false。

## 正式采样门禁

[采样器](../../scripts/memory_sampling.py) 的 request 命令只生成待签内容。按[治理手册](memory-governance.md)在受控环境提供外部锁定计划、登记回执、费用策略和证据。证据 JSON 需包含 entry 固定为 tool_free，以及 coverage、isolation 两份审核材料各自的 SHA-256 小写十六进制摘要。独立管理员须核验原件、生产入口清单、数据来源、供应商费率和外部硬额度。程序检查签名与摘要绑定，材料真实性由保管方审核。

[采样许可](../../backend/memory/authorization.py) 使用 memory-sampling-v1 域，绑定登记、回执、构建、模型、模式、候选策略、全部费率与上限、账本绝对路径和证据摘要。评测人与运维人用不同密钥签署 request 输出的 release 和 digest，签名覆盖额度有效期，最长 24 小时。发行方从外部固定信任根、签名和唯一账本绑定。演练中的临时密钥仅存在于进程内。

建账前验签并独占登记占用文件，发送前核验账本、授权、构建与费用预留。未授权、单签、过期、扩大额度、更换目录、证据变化、演练改正式及同目录重建均拒绝。发送结果未知时保留最坏费用并阻止继续采样。紧急撤销使用账本 revoke；同一用户回滚整个目录或跨主机复制仍需外部单写保管防护。已建账的信任信息是快照，外部撤销须同步至账本。

## 正式灰度条件

1. 外部独立锁定集和供应商真实用量均通过验收，配对质量、召回、隔离、分组成本和总体 15% 增幅检查全部满足。当前缺少 locked、provider_usage。
2. 外部逐笔账单、测量包和采样账本一致，构建未变化，迁移备份与恢复演练通过。正式发布票据重新双签。采样许可不作为发布签名。
3. 宿主按实际入口和隔离环境独立计算 acceptance 并传给 route。项目、入口、证据、策略、签名或账本不匹配不得启用。首次无窗口时仅观察。首个健康窗口至少达到审批策略规定的配对数，之后持续提交有序窗口。演练使用 100 对、60 秒、1% 错误率，退步率上限 2%，无越权和失效注入。
4. 本轮健康窗口 132 对，仅观察。超过 15% 上限一个 Token 后停用，重开账本仍停用。独立数据库异常票据触发冻结与恢复，恢复副本保留新增记录并通过完整性和外键检查。实际停写、实时遥测、外部撤销和流量控制仍由部署宿主执行。

## 离线复核

构建摘要为 `c54b314603cd7bea64c47a79abe2904868bf68e71530d8427d8dc193497e9d05`。报告 SHA-256 为 `10d877244fdb2de80234dff18597d6e2c9ad97563bede999e79e11f3bf66b948`。从项目根目录运行以下命令，不重放已消费的测试集。

```sh
export ODELE_DB=:memory: ODELE_MEMORY_MODE=auto HF_HUB_OFFLINE=1
.venv/bin/python scripts/memory_readiness.py check docs/design/memory-readiness-sample/frozen --seal 5e956c088685e2a3ba96b2396ca17ebd98ada0a92c2c201f728385a03705f2b2
.venv/bin/python -m unittest discover -s backend/memory -t . -q
.venv/bin/python -m unittest backend.test_reviews backend.test_worker_runtime backend.test_session_keys -q
```

如需另做离线演练，使用两个新目录及本地 tokenizer.json，外部固定 prepare 输出为 SEAL。原始 started 标记应保留。

```sh
.venv/bin/python scripts/memory_readiness.py prepare "$NEW_SET" --tokenizer "$TOKENIZER"
.venv/bin/python scripts/memory_readiness.py run "$NEW_SET" --seal "$SEAL" --tokenizer "$TOKENIZER" --output "$NEW_RESULTS"
```
