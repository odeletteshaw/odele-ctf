# P1 工程实施计划与 v1 契约

[AF-1 同条件矛盾与联合审核](memory-disputes.md)已完成无工具入口离线复测。[AF-2 报告任务控制台](memory-report-console.md)已通过无工具模拟验收。[AF-3 受控报告入口](memory-report-gate.md)已完成模拟闭环，短输入成本超限触发停用。[AF-4 恢复与发布互锁](memory-recovery-interlock.md)已完成本机模拟验收。正式效果与生产部署仍待验证。以下保留原阶段记录。

[最终工程收敛审计](memory-p1-final-audit.md)复核了七份设计与多批次链路。正式验收版本暂缓冻结，待处理同批矛盾、用户入口、测量路径及恢复门禁。

[多批次运行与 12 份报告验收](memory-multibatch.md)已通过受信无工具单 Agent 和多 Agent 离线复测。下文保留历史阶段结论。正式采样与灰度仍未开启。

[A3-3 独立计量账本](memory-billing.md)已完成离线复测。会话清理保留无正文计量记录，真实供应商对账与生产准入仍待验收。

[A3-2 输入来源管理](memory-inputs.md)已通过无工具单节点和团队离线复测。Job 改用带来源的输入片段，宿主须在用户输入时建立来源。

[A3-1 运行终态与启动幂等](memory-terminal.md)已完成受信无工具任务离线复测。历史审计结论保留。

[第三次整体工程审计](memory-p1-audit-3.md)确认记忆内核基本收敛。跨会话单批复测通过，收尾状态、来源边界、计量范围及生产覆盖仍待解决。正式采样和灰度暂缓。

[普通会话共同链路与 F3 离线复测](memory-session-tasks.md)覆盖受信无工具单节点和团队任务。真实供应商账单及全量生产入口仍待验收。以下保留原阶段记录。

[F4 批次原子发布](memory-batch.md)已通过偏好审核和无工具业务任务离线复测。以下保留原阶段记录，生产准入仍待验收。

[F1 与 F2 离线复测](p1-audit-2/retest.md)已通过原复现场景。历史输入需由宿主声明来源，中断时保留已过滤字段以便复核。以下保留原阶段记录，正式验收尚未通过。

[第二次整体工程审计](memory-p1-audit-2.md)记录了修复前的阻断项。共同生产入口仍待核验。

[模型调用回执与反馈归因](memory-delivery.md)已接入无工具任务和偏好审核入口，验证范围限于离线模拟。原审计中涉及真实供应商、全量生产入口及正式验收的限制继续保留。

[跨会话撤销与失效传播](memory-lineage.md)已覆盖已登记的历史引用、节点产物、检查点及无工具 Worker 发送和返回复核，完成离线验证。生产入口覆盖与供应商送达回执仍待核验。以下保留原阶段记录。

[长期记忆形成与可信度](memory-formation.md)已接入显式结构化产物确认、审核补证及期限管理。单 Agent 与多 Agent 已完成离线验证，通用生产入口仍需提供授权原文。下文保留原审计与规划口径。

[普通会话归档与恢复](memory-lifecycle.md)已接入 P1 会话边界。默认按整轮记录，分步重启恢复在无工具模拟任务中验证。跨会话撤销与实际发送反馈仍待验收。

**[P1 整体完成度审计](memory-p1-audit.md)**　共同验收尚未通过。普通会话的运行恢复、任务来源转候选、跨会话撤销和实际发送回执仍有缺口。P1.8 结论限于隔离仿真。

[统一架构](memory-p1.md) · [DDL](../../backend/memory/migrations/001_core.sql) · [副本迁移](../../scripts/migrate_memory.py) · [Python 契约](../../backend/memory/contracts.py) · [基础测试](../../backend/memory/test_p1.py)

**当前交付**　[P1.8 上线前收敛](memory-readiness.md)完成隔离仿真与费用授权演练。仅无工具业务 Worker 在候选范围内，正式采样和灰度均未开启。

## 1. 数据库边界

目标是扩展已有的控制台 SQLite 库，依赖 sessions(id)。空库部署应先由现有建库流程建立基础表。新 ID 由宿主生成且不可复用，统一 TEXT，历史 session_id 和 legacy_id 仍为整数。时间为 UTC Unix 毫秒，旧表时间原样保留。新连接必须显式打开 foreign_keys。JSON 列只存经过字段白名单和结构校验的数据，SQL 不校验 JSON 的业务含义。

| 21 张新表 | 关键约束与职责 |
| --- | --- |
| schema_migrations、legacy_map | 文件校验和、来源 ID、旧表与整数主键映射。旧数据仅登记为 quarantined |
| memory_scopes、runs、run_transcripts | scope_id 与 run_id 共用运行范围标识。恢复校验同项目、同会话及有效父检查点。原文在 reset 前保存 |
| node_attempts、memory_events、checkpoints | 暂存时 publish_seq 和 object_id 均为空。发布时一起赋值。检查点通过复合外键引用本运行发布序号 |
| memory_objects、memory_items、memory_revisions | 对象持有状态。创建条目时头指针为空，随后插入对象与版本，最后用预期锁版本切换头指针。头指针不能跨条目 |
| memory_sources、memory_conflicts、context_dependencies | 证据与反例分组，冲突端点按 ID 排序。递归触发器拦截循环依赖，改边须事务内删除重建 |
| memory_candidates、consolidation_decisions、memory_transitions | 候选按范围和指纹去重。一个审核操作可包含多条裁决及状态变化 |
| memory_reads、memory_feedback | 分阶段记录实际读取。反馈可定位到运行、请求或单次读取 |
| operation_receipts、memory_jobs | 操作 ID 全局唯一，持久化无正文回执。作业按键去重 |

**应用层必须执行的检查**　作用域与对象类型、尝试和批次归属、状态迁移、来源权限、有效期、下游失效和反馈目标归属。外键不能验证调用者权限。禁止直接暴露 SQL 给节点。删除时先阻断和标记，按依赖顺序清理正文及引用，保留无正文标记。现有 session 删除路径接入前不得将演练副本替换为正式库，否则 runs 的外键会改变旧删除行为。

## 2. 迁移脚本

从项目根目录运行，参数指向已有的离线测试库。省略输出时先备份到受限临时目录，在副本执行完整迁移、对账和检查，结束销毁副本。指定输出时父目录须存在，目标文件必须不存在。保留副本包含原始配置与会话，按敏感文件管理，放在仓库外。

```sh
.venv/bin/python -m unittest backend.memory.test_p1 -v
.venv/bin/python scripts/migrate_memory.py --source /path/to/offline-test.db
.venv/bin/python scripts/migrate_memory.py --source /path/to/offline-test.db --output /path/to/new-copy.db
```

- 脚本要求显式 source，不隐式连接 ODELE_DB 或默认个人库。以 mode=ro 打开源，使用 SQLite backup 创建一致副本。成功后才以不覆盖的硬链接方式发布 0600 文件。
- v1 核心建表与迁移日志初始化在同一事务内完成，旧行按批次登记。已有 sessions 是必需条件，memories 和 lessons 可以缺失，计数 null 表示缺表。每个现存旧 ID 登记一次，不复制正文到新表，不重算向量，不发布经验。
- 对已迁移副本重复演练时检查脚本校验和、对象名称、旧 ID 集合、外键及完整性。created=false 表示复用已有账本。检测到新旧 ID 漂移或已删 ID 重新出现则拒绝。建立迁移清单后，逐行校验可识别同一 ID 下的内容变化。不同原库独立演练会生成不同来源 ID，不可合并账本。
- 首次发布后冻结 001 文件，所有变更追加新版本。当前脚本只支持 v1。独立的离线日志记录来源、批次和删除标记。详见第 11 节。生产回退遵循统一方案，不用旧副本覆盖新写入。

## 3. Python 边界

本地 DTO 使用冻结 dataclass，引用集合使用 tuple。Protocol 用于替身与依赖注入，不自动实现序列化或运行时授权。请求进入服务端时须检查协议版本、绑定身份、枚举、长度、截止时间和 JSON 字段。禁止反序列化不受信的 Python 对象。

| 视图 | 调用者 | 返回语义 |
| --- | --- | --- |
| MemoryManager | 受信宿主、用户控制台 | start_run 返回运行代理，checkpoint 返回已提交快照。items 与 candidates 按稳定 ID 分页。保存偏好返回版本 ID，submit 返回候选 ID，review 返回操作回执 ID，delete 返回作业键 |
| RunMemory | 调度器与模型调用适配器 | open_wave 返回批次与三个失效版本，bind 获取当前节点代理。commit_wave 返回已持久化检查点，close_run 返回最后版本，0 表示未提交 |
| NodeMemory | 绑定单次尝试的工具闭包 | recall 区分 ok、empty、unavailable。observe 返回暂存事件 ID，propose 返回候选回执 ID，feedback 返回反馈 ID。没有批准或撤销接口 |

首次运行 expected_version=0，首个检查点版本为 1。提交时 completed 为完成的 attempt_id 列表，event_ids 必须属于这些尝试。未发布前的提案保留暂存引用，提交时转换为对象 ID。组装和校验须重查 attempt_id 与授权版本，不信任客户端回传正文。missing_required 非空不得发送。

**错误约定**　ConflictError 表示旧版本或操作 ID 对应的负载变化，映射 409。PermissionError 表示无权访问，ValueError 表示字段无效，TimeoutError 表示截止时间已过。超时不代表写入失败。重试换 request_id、保留 operation_id。服务端先检查身份，再按不可变业务参数摘要复用回执，摘要不含传输 ID 与截止时间。重放回执不能恢复已撤销正文。

## 4. 后续工程顺序

| 工作包 | 开始前提 | 退出条件 |
| --- | --- | --- |
| 0B 仓储与事务 | 本版 DDL 和契约 | 两连接竞争同一版本仅一次成功。异常回滚后无半条记录。删除和失效屏障经重启仍有效 |
| 1 运行恢复 | 仓储通过 | 单节点完成创建、暂存、提交、中断与继续，重试不继承进度。旧会话封存和删除行为有回归测试 |
| 2 长期记忆 | 版本与范围可核验 | 候选确认、纠正、撤销、派生清理和跨项目隔离通过 |
| 3 多 Agent 与控制台 | 运行和审核路径通过 | 队列超时、迟到回执、批次取消、上下文重建和单节点并行团队一致性通过 |
| 4 迁移与评测 | 全读写路径已切换 | 完成来源盘点、正式迁移与回退演练、配对评测和发布审批 |

## 5. P1.0B 存储层

[连接管理](../../backend/memory/database.py) · [事务入口](../../backend/memory/transaction.py) · [仓储集合](../../backend/memory/repositories/) · [并发与回滚测试](../../backend/memory/test_storage.py)

Store 显式绑定已迁移 v1 文件。每次请求使用独立连接。read 以只读模式打开，write 用 BEGIN IMMEDIATE 取得写锁后检查操作和版本。回调内使用同一个 Repositories，禁止自行提交、吞掉仓储异常、执行外部副作用或返回正文。返回值仅允许不透明引用或 None。上下文退出后连接关闭，仓储对象不得跨请求复用。

```python
from backend.memory.contracts import Write
from backend.memory.database import now_ms
from backend.memory.transaction import Store

def revise(store: Store, scope_id: str, item_id: str, expected: int,
           value: str, request_id: str, operation_id: str):
    req = Write(request_id, now_ms() + 3000, operation_id)
    payload = {"actor": "owner", "item": item_id, "expected": expected, "value": value}
    return store.write(scope_id, req, "revise_preference", payload,
                       lambda r: r.items.revise(item_id, expected, value, {}))
```

- 初次登记范围显式传 create_scope。调用方负责先授权，并用同一业务输入生成回调及完整 payload，键为字符串。摘要包含范围、动作和规范化的业务参数。重发保持 operation_id 和业务参数，更换 request_id 和截止时间。相同操作直接返回已提交引用，不执行回调。跨范围、动作或内容复用操作 ID 抛 ConflictError。
- 回执先在事务内部占位，以便审计外键引用。业务数据和 done 状态一同提交。任何向外传播的异常都会回滚，包括 COMMIT 等待锁超时。截止时间限制锁等待和提交前检查，不会中断正在执行的 Python 回调。
- Items 管理条目、版本、状态、审计和失效屏障。Runs 管理基础运行与事件发布。Candidates 支持提交和审核锁。Evidence 按原始输入组计数。Dependencies 维护同范围依赖与反向遍历。Receipts 在事务入口内部使用。
- block(DELETING) 阻断当前头读取、暂停同范围依赖并创建持久删除作业。它不执行物理清理。跨范围传播、原始来源授权、反例触发规则、证据复核、未发布提案转换、作业消费与进程接入由后续服务层完成。存储查询结果不可直接作为模型输入。

验证命令为 `.venv/bin/python -m unittest backend.memory.test_p1 backend.memory.test_storage -v`。测试使用临时文件及独立连接，涵盖并发竞争、同操作重发、异常回滚、提交锁超时和重开后的失效状态。没有运行真实模型、生产数据集或多进程切换。

## 6. P1.1 单节点工作记忆与恢复

[运行服务](../../backend/memory/runtime.py) · [工作状态](../../backend/memory/working.py) · [运行仓储](../../backend/memory/repositories/runs.py) · [进程级测试](../../backend/memory/test_runtime.py)

RunService 由宿主绑定项目和已迁移的 Store。输入为已持久化的 session_id、显式目标引用和按依赖顺序排列的 Step 清单。宿主提供不含敏感内容的短引用、输入版本和复核结果，服务不持有模型、网络连接、授权或实际产物。调用方在操作前生成稳定 operation_id，重发只换 request_id。

| 阶段 | 行为 |
| --- | --- |
| start | 同一事务创建范围、运行、首事件和 v1 检查点。每会话只能有一个活动运行。重复请求返回原 ID |
| advance | 先 begin 并等待提交，再处理工作。核验产物后 confirm 并提交引用。每次操作带预期版本，返回新版本 |
| snapshot | 读取最新或指定历史版本。ready 只包含前提已确认的 pending 项。invalidate 将目标及受影响的已处理下游转为 review |
| finish | completed 需要全部确认。failed、cancelled、interrupted 不伪造进度。可同时封存宿主提供的展示原文，原文不参与恢复 |
| 重启对账 | history(running_only=True) 列举待检查运行。宿主核实对应进程已失效后显式调用 recover_orphans。此操作封存指定运行和尝试，不影响其他活跃会话 |
| resume | 仅允许同项目同会话最近已封存运行的最新检查点。新建运行，继承目标、约束和仍有效的确认项，started 转为 review。变更的输入及下游复核，无法定位的整批版本变化触发整体复核 |
| retry | 仅保留父运行 ID，按新清单初始化。旧约束、产物、事件、原文和进度不复制。旧版历史可查看但不能直接作为当前进度 |

review 不会自动加入 ready。宿主可在检查现有产物后 confirm，或确认可以重新处理后 reset_reviewed。快照格式损坏时回退到上一可解析版本，只按连续发布序号重放已提交的本地状态变更。缺快照、事件断档或不支持的格式均拒绝恢复。首版不检测结构正确但内容遭篡改的快照。

**验证边界**　测试用合成报告和临时库。一个进程被强制终止，另一个案例在发布事务未提交时直接退出。每个案例均由全新进程对账、恢复、确认和完成。另测并发恢复、迟到写入、范围隔离、快照损坏、重试隔离及归档外键。运行命令为 `ODELE_DB=:memory: .venv/bin/python -m unittest backend.memory.test_runtime backend.test_reviews -v`。

本阶段提供宿主调用接口，尚未改动现有控制台重试或 worker 入口。现有会话删除仍需在正式切换前接入统一清理，不能依靠旧连接的外键开关。进程被强杀时，仅已持久化的事件与检查点可恢复，未提交原文不能补造。跨会话长期记忆的撤销重检与模型发送由后续接入层处理。

## 7. P1.2 项目长期记忆

[LongTerm 服务](../../backend/memory/longterm.py) · [清理事务](../../backend/memory/purge.py) · [一致性测试](../../backend/memory/test_longterm.py)

LongTerm(store, project) 是受信宿主的项目级服务。调用前由宿主鉴权、筛除禁存字段并绑定项目。它不是供模型直接调用的工具。沿用 v1 结构。读取 get 返回管理视图，暂停、撤销、删除中和删除完成的条目均无正文。实际召回仍需 P1.3 的条件、有效期和权限检查。

| 操作 | 并发与核验规则 |
| --- | --- |
| attest | 审核者先核对原始材料，再登记主张、条件、证据方向、输入组和来源的摘要。系统校验绑定关系、来源状态与范围，不自动判定自然语言真假。宿主保留来源定位，摘要无法还原原文 |
| submit / pending | 生成待审候选，按内容与来源集合去重。未确认的候选不生成正式条目 |
| review | approve 新增或追加同主张的来源。correct 仅可修正同一条件变体。已有目标须显式给 item_id 和锁版本，候选自身另有预期版本。审核、头指针、来源、冲突、依赖及回执同事务提交。返回条目 ID，拒绝时返回候选 ID |
| save_preference | 用户明示的项目偏好可直接写入，首次 expected=0。修改时验证锁版本 |
| refute / withdraw_source | 向现有头版本登记已核验反例，或撤回一份核验声明。直接受影响的生效版本暂停，沿依赖反向失效。来源撤回后有其他独立支持也须复核 |
| revoke / recheck | 撤销不恢复旧版。显式复核仅允许处于暂停状态且无未决冲突、有有效支持、无有效反例、前提仍有效的版本。旧下游不自动重新生效 |
| bind_run_copy | 将同项目运行的已发布确认事件绑定到实际使用的版本。继续执行时为继承项登记来源边。后续失效在读取工作状态时覆盖旧快照，必须重新确认 |
| impact / delete / pending_deletions / cleanup / job_status | 预览同范围下游，带版本提交删除，立即阻断读取。宿主重启后可枚举待清理作业并逐个提交。清理失败保留屏障和 pending 状态。无后台定时器 |

**冲突边界**　按类型、逻辑键、规范化的扁平等值条件分组。一个键在同一条件下只表达一个值。同条件不同值须显式纠正，部分重叠且正文有差异则保守暂停双方。互斥变体并存。确认撤销一方后另一方仍需复核。该规则不能识别自由文本同义表达、范围表达式或跨键语义冲突。

**清理边界**　删除项目条目时清空所有版本的正文、条件及关联候选草稿，清除直接复制链上的对应版本与已登记事件载荷中的产物引用，取消相关未完成作业。保留无正文审计 ID 与删除标记。仅依赖旧前提的记录保留自身内容并暂停，保留指向删除标记的依赖以禁止误恢复。检查点原始结构仅允许不透明引用，服务读取时移除失效产物引用。此操作不负责物理覆写 SQLite 空闲页、清除未登记副本、原始会话、用户源文件、历史库和外部备份。旧库映射、模型上下文、评测快照及索引需在相应接入阶段单独核对。

**验收**　运行 `ODELE_DB=:memory: .venv/bin/python -m unittest backend.memory.test_longterm -v`。合成用例覆盖并发审批、来源组去重、证据撤回、条件冲突、纠正后旧下游暂停、重启清理、失败回滚、删除后防重放、已恢复运行的再次失效和重新确认。

## 8. P1.3A 召回与记忆上下文

[检索视图](../../backend/memory/retrieval.py) · [预算与组装](../../backend/memory/context.py) · [测试](../../backend/memory/test_retrieval.py)

宿主针对一个已登记且运行中的 node_attempt 创建 Access 和 Retrieval。Access 是服务端授权清单，模型不能自行设置 project、attempt、授权键、全局偏好范围、已确认条件或预算。query.condition_refs 用于绑定请求身份，宿主须先将可信引用解析成 conditions，不能把用户提供的 ID 自动当成已核验的事实。stage 和 purpose 为保留条件。宿主更改授权、材料或当前要求时须丢弃旧视图并重新绑定。

1. recall 校验运行、项目、尝试和查询身份，冻结视图创建时的版本 ID 上限。偏好按键处理本次覆盖、项目、全局的优先级。事实按键与类型严格相等的条件过滤。经验从授权主题内按任务目的或关键词召回，采用 Unicode NFKC 和大小写归一化。英文标识符按完整边界匹配，中文使用短语。排名依次考虑目的、条件具体程度、证据等级、命中词数、键名命中、核验时间与版本 ID。正常无结果为 empty，读取失败为 unavailable。
2. assemble 不信任回传的正文和排名。按当前头版本、对象状态、有效期、复核期限、未解冲突、有效来源和依赖重新构建。必要前提必须同时获授权、适用并且能完整放下。缺失必需事实时返回空正文与 missing_required。历史会话、原始工具记录、候选草稿和 episode 均不属于此读取通道。
3. Budget.window 减去 output、required_input 和 margin 得到本次可用空间。required_input 由调用方预先计入系统要求、工具定义、消息封装和非记忆正文。allowance 可进一步缩小经验限额。经验最多 3 条、600 token，共享前提只渲染一次。优先保留必需事实，随后选择偏好、补充事实和经验；预算不足时跳过整组，不截断。默认 byte_estimate 按 UTF-8 字节估算，不等于目标模型 token 数。生产适配器应传入目标模型计数函数并复核完整请求。
4. validate_context 比较视图、尝试、检查点、失效版本及重建后的完整 Context，包括正文、引用和成本。send 才允许使用。rebuild 要求重新取得视图和组装，pause 表示当前不能发送。计数前后使用独立读取事务，发现撤销或过期则废弃旧结果。校验只保证到最后一次读取，已交给模型的数据无法撤回。

**接入边界**　这是独立服务层。P1.3B 调度器负责尝试登记、共享批次快照、条件引用解析、宿主授权与失效通知。模型适配器负责替换旧记忆区、剔除受污染的历史消息、记录真实发送清单以及调用前后校验。当前不会扫描任意自由文本，也不改造现有控制台或向量工具。P1.3A 没有引入向量融合或新依赖。

验证命令为 `ODELE_DB=:memory: .venv/bin/python -m unittest backend.memory.test_retrieval -v`。固定合成数据按预期版本集合和实际渲染正文断言，覆盖正例、干扰项、空结果、跨节点、跨项目、条件变更、作业取消、过期、证据撤回、清理重启、篡改和计数期间撤销。此处不推断真实任务成功率。

## 9. P1.3B 本地进程通信与节点身份

[宿主 MemoryServer](../../backend/memory/ipc.py) · [Worker MemoryClient](../../backend/memory/client.py) · [协议](../../backend/memory/wire.py) · [进程测试](../../backend/memory/test_ipc.py)

### 使用路径

1. 宿主先通过 RunService 创建运行。为同批每个节点构造 Policy，包含 Node、受信 Access、可写观察类型与字段，以及是否允许提案。Access 的 attempt 占位值由宿主替换。仅开放业务已脱敏的字段，字段白名单不负责判断任意文本是否含秘密。
2. 每个运行批次创建独立 MemoryServer。open_wave 在单笔事务中校验项目、活动运行、依赖和同批唯一节点，分配 attempt_id，冻结各节点可见版本。返回 worker 端套接字和只交给调度器的 grants。不要把句柄写入数据库、日志、模型文本或工具参数。
3. 使用 spawn 把套接字及 grants 传入子进程，父进程启动成功后关闭自己手中的 worker 端副本。worker 创建一个 MemoryClient，调度器通过 bind(node_id) 向每个线程提供其专属 NodeClient。模型调用适配器可调用 assemble 与 validate_context。授权信息由服务端查表，节点不能自行指定项目或扩权。
4. 宿主使用 commit_wave 显式选择完成的 attempt_id、暂存事件和预期检查点。事件按节点 ID 和节点内写入顺序发布，来源不全、尝试未完成或检查点过时时整批回滚。仅封存不发布使用 finish_wave。propose 产生的是运行内提案事件，不能替代 P1.2 的核验声明和项目审核。宿主仍须在接入层完成脱敏提案转交。
5. 两端均使用上下文管理器关闭。服务器关闭时取消本批尚在运行的尝试。新批次重新开通道和分配身份。若宿主本身崩溃，由 P1.1 核实孤立运行并封存，不能复用旧授权。

### 消息、重试与失效

- 采用本机 socketpair 双向流，无监听地址。消息为四字节网络序长度与 UTF-8 JSON，单帧上限 512 KiB。运行中不解析 Python 对象序列化消息。默认 4 个处理线程、最多 32 个在途处理任务，超额返回 BusyError。一个响应线程按请求 ID、尝试 ID 与独立传输随机值关联等待者。超时或已完成请求的迟到响应被丢弃。
- 仅 TimeoutError 与 BusyError 自动重试，默认每次 1500 毫秒、最多重试一次，同时受调用者总截止时间限制。重发更换传输 ID，写入保留 operation_id，摘要覆盖节点和负载。断线唤醒等待者，不能推断写入失败。open_wave 发放的一次性授权不支持凭回执重放。
- 每 100 毫秒检查作用域版本、运行状态、尝试、检查点和可见条目期限。通知可用 wait_invalidated 等待，客户端同步使在途请求失效。主动通知仅降低感知延迟。读取与返回前的独立检查负责阻止已经失效的结果。校验记录使用 validated 阶段，成本暂记零；不能把它计为模型实际使用。
- 身份边界为受信宿主与受信调度器。一个 worker 内共享进程的线程不具备操作系统级隔离。单独代理防止误用和越范围参数，不允许把持有整批 grants 的客户端交给模型或不受信代码。

验证命令为 `ODELE_DB=:memory: .venv/bin/python -m unittest backend.memory.test_ipc -v`。使用临时 SQLite、真实 spawn 子进程与并发线程，覆盖同 ID 乱序、重发、伪造句柄、跨节点读写、反馈归属、截止时间、拥塞、断线、批次提交、撤销和到期。尚未替换生产 worker、旧接口和控制台。

## 10. P1.3C 管理接口与控制台

本地单用户控制台沿用原有信任边界。仅在受信主机使用，未引入多用户认证。后端按进程启动时的 ODELE_DB 选择文件，以 ODELE_MEMORY_PROJECT 绑定项目，默认 local。管理请求无法指定其他项目。切换路径、项目或模式时先停止旧进程，再启动后端并刷新页面。禁止在运行中的库上原地迁移。

| ODELE_MEMORY_MODE | 未迁移库 | 已迁移且 v1 校验通过 |
| --- | --- | --- |
| auto（默认） | 使用原记忆页和旧接口 | 使用 P1 管理页和兼容接口 |
| p1 | 关闭记忆 | 使用 P1 |
| legacy | 使用旧版 | 关闭记忆 |
| recovery | 关闭记忆 | 保留管理和进度，暂停召回与提炼 |
| off 或未知值 | 关闭记忆 | 关闭记忆 |

检测到不完整的迁移、未知版本或校验和不匹配时关闭记忆。启动不自动迁移。按第 2 节生成新副本后，可用以下命令在本机验证。副本可能含有配置与令牌，请仅使用隔离的测试数据。

```sh
ODELE_DB=/path/to/new-copy.db ODELE_MEMORY_PROJECT=local ODELE_MEMORY_MODE=p1 .venv/bin/python -m uvicorn backend.app:app --host 127.0.0.1 --port 8765
```

在 frontend 目录启动 npm run dev，访问 /memory。先检查项目标签和隔离记录数量。旧 memories 默认保持隔离；2026-12-28 生产切库时按用户要求删除（原文仅存 `sessions.db.legacy`），不再进入 P1。旧 lessons 由用户在库外核对，手动提交脱敏内容、证据标识、输入组与可选旧编号。核验是用户声明，系统只保存来源和组的摘要。不同来源副本使用同一输入组。旧统计与向量不作为证据。

### 10.1 管理操作

[API](../../backend/memory/api.py) 统一使用 /api/memory 前缀，读视图见 [console.py](../../backend/memory/console.py)。写请求带 operation_id，超时重试使用相同 ID 和相同业务参数。expected 和 version 均指 lock_version。合并证据也会修改锁版本，不能用 revision_no 代替。遇到 409 应重新查看并确认。

| 路径 | 用法 |
| --- | --- |
| GET /status | 模式、项目、待关联的旧经验编号与待清理作业 |
| GET /items | 按 kind、state、source、q 过滤，limit 和 offset 分页 |
| GET /items/{id} | 版本时间线、条件、来源 ID、来源及输入组摘要、核验人和状态。撤销后隐藏各版本正文 |
| POST /items | preference 携带 expected 直接保存。fact 和 lesson 需 verified、source_ref、input_group。核验、候选和旧编号预留同事务提交 |
| GET /candidates 和 POST /candidates/{id}/decisions | approve 批准新内容或合并相同主张的证据，correct 修正，reject 驳回。已有目标须传 target 与 version。驳回释放预留 |
| POST /items/{id}/revoke 和 /recheck | 撤销或对暂停项重新复核。未解决的冲突与无效证据会阻止恢复 |
| GET /items/{id}/impact 和 DELETE /items/{id} | 查看版本数、关联旧编号和依赖数。删除立即封锁内容，返回 job_id |
| GET /jobs/{id} 和 POST /jobs/{id}/cleanup | 查看或执行清理。页面提交删除后立即执行，失败或重启时通过“继续清理”重试 |
| POST /feedback | 按项目校验 run_id 与 run、request 或 read 目标。未命中可在运行上记录 missing |

### 10.2 兼容与验证

旧 GET /lessons 仅投影经审核映射、在有效期内且有有效支持证据的当前版本。signal 取逻辑键，action 取当前内容，category 固定为 lesson，旧计数和成功标志使用占位值。旧 DELETE /lessons/{id} 按唯一来源解析，沿用原请求与 ok 返回值。歧义返回 409。清理时同一事务擦除版本、关联副本和已映射旧行，保留删除账本。撤销保留原始行供审计，禁止回退旧读路径。

已迁移库停止旧 Manager 自动归档和 Agent 直接检索、写入、删除及离线蒸馏导入。未绑定新身份的 worker 不获得项目数据。已有运行记录的会话禁止从旧入口直接删除。完整会话清理、真实 worker 接线和生产回退演练仍需单独处理。off 关闭整个管理面，不作为生产回退手段。

```sh
ODELE_DB=:memory: .venv/bin/python -m unittest discover -s backend/memory -t . -q
ODELE_DB=:memory: .venv/bin/python -m unittest backend.test_reviews -q
```

[管理面集成测试](../../backend/memory/test_api.py) 使用临时 SQLite、FastAPI TestClient 和独立解释器，覆盖并发审核、幂等重放、版本冲突、拒绝跨项目访问、旧编号歧义、清理故障回滚、重启后重试和再次迁移对账。

## 11. P1.4A 离线迁移、对账与回退

[本次演练报告](memory-rehearsal.md)记录了默认库的汇总结果。脚本只接受显式路径，源库用只读事务和 SQLite backup 获取一致快照，包含已提交的 WAL 内容。每个独立来源单独运行且不合并同号旧行。命令示例中的文件均指离线副本，输出目录应位于仓库外并限制访问。

```sh
.venv/bin/python scripts/migrate_memory.py --source /private/path/old.db --inventory-only
.venv/bin/python scripts/migrate_memory.py --source /private/path/old.db --drill --batch-size 32
.venv/bin/python scripts/migrate_memory.py --source /private/path/old.db --drill --output /private/path/p1.db
```

- 盘点打印已知表的列名、行数及异常计数。凭据、正文、向量和行摘要均不出现在报告中。输出数据库包含原始内容，按敏感文件管理。输出文件和 SQLite 旁文件必须不存在。通过校验后以硬链接发布权限为 0600 的副本。
- [离线日志](../../backend/memory/migrations/rehearsal.sql)与应用 v1 DDL 分离。migration_snapshot 记录来源、脚本摘要、状态、冻结摘要及回退基线。migration_manifest 逐行登记完整旧行摘要、批次与删除标志。每批映射、清单和进度同事务提交。按各表已登记的最大整数 ID 继续，不假设 ID 连续或从 1 开始。
- copying 状态禁止进入应用。--drill 对非空旧库在首批提交后模拟中断，再打开同一副本校验冻结摘要并续跑。命令默认使用临时目录。若进程异常退出且仍保有未完成副本，可将它作为 --source 指定新输出，续跑前须确保副本可信且未发生写入。已有旧版 v1 首次补建日志时只能以当时可见的内容为基准，保留已有删除记录，不推断缺失映射。
- [对账](../../backend/memory/audit.py)检查来源、逐行摘要、悬空引用、已批准的目标、各状态计数、删除清理结果、外键和完整性。删除同事务清空旧行摘要并保留标记。出现同 ID 内容变化时审核或清理被拒绝。业务记录不符时停止发布，保留最新有效库供核查。

### 11.1 异常回退

维护窗口内停止后台写入、导入脚本与 worker。使用当前最新完整副本作为 --source，切换前的已验证备份作为 --recover-from。以下命令只生成新文件，不修改后端路径。

```sh
.venv/bin/python scripts/migrate_memory.py --source /private/path/current.db --recover-from /private/path/old.db --output /private/path/restored.db
```

1. 返回 legacy 时，当前逻辑数据与刚迁移完的基线一致，原备份也匹配迁移时的完整来源摘要。恢复副本可用 auto 打开。
2. 返回 recovery 时，保留最新 P1 全量快照，包括切换后新增、撤销、已删除和待清理状态。即便以 auto 或 p1 打开此副本仍处于恢复模式。管理页面、运行进度与清理可用，兼容列表为空，节点召回和提案停用。临时降级也可以在原 P1 库上用 ODELE_MEMORY_MODE=recovery 重启。
3. 对持久恢复副本，完成清理、检查对账结果、停止写入后，用下列命令生成重新启用的候选副本。未完成删除时拒绝生成。验证后再将 ODELE_DB 指向候选副本并重启。

```sh
.venv/bin/python scripts/migrate_memory.py --source /private/path/restored.db --resume-p1 --output /private/path/checked.db
```

恢复依赖最新有效状态。当前库不可读、来源存疑或对账失败时停止切换，不能用旧备份推断其后新增或删除的数据。该机制不支持跨库合并、外部备份擦除或丢失最新库后的日志重放。

## 12. P1.4B 配对评测与反馈

[离线回放命令](../../scripts/evaluate_memory.py)支持独立临时库中的合成任务和固定测量复算。[评测报告与验收协议](memory-eval-report.md)记录分组、指标、建议阈值及反馈操作。本轮合成报告未达到正式切换条件。控制台可对原读取版本提交反馈。真实模型用量与实际分发仍须由受信宿主采集。

## 13. P1.4C 召回优化与验收复测

宿主通过 Access 的 strategy 字段选择 p1-text-v2。默认保留 p1-text-v1。开发回归可运行 `.venv/bin/python scripts/evaluate_memory.py --strategy p1-text-v2`。独立样本封存、三组复测、用量及发布阻断原因见[复测报告](memory-retest.md)。

## 14. P1.4D 成本与验收准备

可由宿主显式选择 p1-text-v3。紧凑经验采用请求内引用表，独立请求完整计费。共同请求的重复块由宿主验证后合并。详见[成本报告、样本和联合验收命令](memory-cost.md)。默认策略保持不变。

## 15. P1.4E 正式验收与受控切换准备

[验收记录与操作手册](memory-release.md)涵盖三次真实用量探测、外部测量包对账、双人签名预检及异常回退。尚未放行灰度，默认策略不变。

## 16. P1.4F 外部测量包和验收演练

[操作流程和演练记录](memory-bundle.md)覆盖排除集核对、采样前登记、打包、逐调用复算、双签和回退。预检要求外部登记回执和摘要。离线演练不能触发灰度。

## 17. P1.4G 正式采样准备与发布治理

[执行器与灰度治理手册](memory-governance.md)覆盖登记保管、调用前预留、逐次结算、账本复核、灰度停止及恢复副本。真实模型与生产路由未启用。

## 18. P1.5 偏好审核 Worker 与会话清理

[接入范围与端到端验证](memory-worker.md)记录无工具偏好审核 Worker、发送前复核、恢复重试、会话事务清理及限制。默认策略和实际模型调用配置不变。

## 19. P1.6 正式效果验收准备

[离线效果报告与复算方法](memory-effect.md)记录独立生成的合成留出任务、真实召回及上下文、模拟模型判分、本地分词器用量、发布门槛和阻断条件。正式发布未放行。

## 20. P1.6B 高频成本与验收收敛

[v4 候选与切换评审](memory-frequency.md)覆盖紧凑经验编码、高频任务独立门槛、逐查询送达保护、样本代表性和生产放行条件。默认策略保持不变。

## 21. P1.6C 验收候选集与上线前审计

[P1.6C 业务仿真与上线前审计](memory-business.md)已冻结两套各 132 组样本。演练集 Token 增幅 6.91%，保留集未运行，真实费用上限为零，暂缓发布。

## 22. P1.7 盲测与灰度准备

[P1.7 盲测与受控灰度准备](memory-blind.md)完成新样本离线演练。无工具 Worker、独立评分、模拟账单对账和恢复副本通过验证。真实采样与生产切换仍未授权。

## 23. P1.8 采样授权与切换条件

[P1.8 上线前收敛](memory-readiness.md)完成隔离仿真与费用授权演练。仅无工具业务 Worker 在候选范围内，正式采样和灰度均未开启。
