# A3-3 独立计量账本

[项目账本](../../backend/memory/billing.py)与会话共用 SQLite 事务，使用[单独的表](../../backend/memory/migrations/billing.sql)。会话删除后仍能逐调用核对费用。物理数据库丢失或回滚依然需要外部账单及备份对账。

## 从登记到结算

1. 发送前校验通过时，[调用登记](../../backend/memory/calls.py)与计量登记在同一事务提交。计量 ID 由本次调用身份确定。登记后进程退出，无法断言请求是否扣费，保留待核对记录。
2. 适配器可提供 send_metered(text, charge_id)，把不含正文的计量 ID 交给受信账单系统。兼容 send(text)。没有可靠关联时禁止根据时间、相同 Token 数或相邻行猜测归属。
3. 返回时同事务更新调用明细、版本发送记录和账本。重复投递同一回执不增加用量。不同调用占用同一回执摘要会进入异常状态，原会话删除后仍受唯一约束。
4. 受信宿主提供每次运行的全量账单，每行包含回执 SHA-256 摘要、输入 Token、输出 Token、可选的整数纳美元金额。前三项须与每次成功调用逐笔匹配，顺序无关。账单先独立提交，随后原子发布任务结果。发布回滚不会抹掉已核对的费用，也不会单凭付款生成候选。
5. [删除会话](../../backend/memory/session_cleanup.py)时，标记账本删除时间，清理原调用明细、正文、反馈及会话记录。删除失败则一并回滚。账本保留项目、计量 ID、回执和账单摘要、时间、状态、计数及金额，不保存会话 ID、运行 ID、提示、输出、记忆版本或人员信息。
6. 旧库在首次相关写入或清理前，在事务内建立账本并回填尚存调用。升级前的只读查看也覆盖这些记录。旧账单没有价格时保留金额未知。此前已被清理的调用无法从本地重建。

## 迟到账单

仅受信宿主在核实外部账单后调用以下接口。一次可补一笔或多笔。运行仍活跃、项目不符、计量 ID 不存在、回执被占用、计数或已登记价格冲突时拒绝整批。已记录为重复或不匹配的异常不自动解除。重发相同账单保持幂等，允许对原先没有金额的已核对用量补充价格。不会恢复会话或改写当时的任务结果。

```python
from backend.memory.billing import Bill, reconcile

lines = [Bill(charge_id, receipt_digest, input_tokens, output_tokens, nano_usd)]
proof = reconcile(store, project, write_request, lines)
```

金额按整数纳美元累计，1 USD 等于 10 亿纳美元。金额由宿主提供，未配置模型价格或自动换汇。零费用必须明确给出 0。真实账单来源、费率及获批上限仍需按正式验收协议验证。补账没有开放给模型或普通 HTTP 请求。

## 统计与验证

[反馈页](../../frontend/src/pages/MemoryFeedback.jsx)区分会话调用明细、计量账本与版本评价。GET /api/memory/feedback 按项目提供 calls、billing 和 call_totals。两种明细独立分页，共享同一数据库读取快照。

| 字段 | 统计范围 |
|---|---|
| total、retained、erased | 累计调用、仍保留会话明细的调用、已删除会话的调用 |
| pending、unsettled | 未确认返回且未结算的调用、所有未核对账单的调用 |
| matched、total_tokens | 原始回执计数匹配的调用及其用量小计 |
| statement_matched、known_tokens | 已逐笔核对的记录数及用量小计，含迟到补账 |
| statement_tokens | 全部用量核齐才返回总数，否则为 null |
| priced、known_nano_usd | 明确提供金额的笔数及金额小计 |
| cost_nano_usd | 每笔均有金额才返回总费用，否则为 null |

[第三次审计原记录](p1-audit-3/results.json)删除中断会话后只剩 1 笔，错误呈现 243 Token 为完整用量。[复测记录](p1-audit-3/retest-billing.json)删除前后均保留 3 笔调用、1 笔待确认返回、1 笔已核对，完整用量保持未知。

[专项测试](../../backend/memory/test_billing.py)在临时迁移库、独立宿主进程和模拟传输下覆盖单节点及双节点中断、进程重启、删除后迟到补账、并发重放、跨项目拒绝、金额缺失、重复回执、发布失败、旧库回填及删除回滚。仅测试替身使用合成费率。

```sh
export ODELE_DB=:memory: ODELE_MEMORY_MODE=auto HF_HUB_OFFLINE=1 DEEPSEEK_API_KEY='' CTF_API_KEY=''
.venv/bin/python -m unittest backend.memory.test_billing -v
PYTHONPATH=.:docs/design/p1-audit-3 .venv/bin/python -c 'import probe; print(probe.incomplete())'
```
