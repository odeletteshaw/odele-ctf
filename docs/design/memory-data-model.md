# Memory Manager 数据模型与记忆关系

[统一架构、P1 范围与迁移方案](memory-p1.md) · 本专题的实现边界以统一方案为准。

[总体方案](memory-system.md) · [可信度规则](long-term-memory.md) · [多 Agent 协议](memory-manager.md)

**P1 决策提案**　先建一张可追溯的依赖图，用 SQLite 存储。显式记录来源、版本、反例和受影响的产物。暂缓全领域实体抽取、通用知识图谱和独立图数据库。下文细化总体方案的逻辑表，实际数据库尚未迁移。

## 1. 从一次纠正看模型

用户确认报告模板 v2 的修订号字段是 revision。节点 A 和 B 用同一份模板定义核对了两批报告，C 汇总。用户随后纠正字段定义。系统需要同时回答四个问题。

| 问题 | 读取路径 |
| --- | --- |
| 当时用了哪条定义 | C 的产物 → A、B 的结果 → 定义 F7 第 2 版 |
| 有多少独立证据 | F7 第 2 版 → 已核验支持 → 原始输入组去重。两个节点引用同一份定义仍只有一份依据 |
| 哪些内容必须重查 | 从 F7 第 2 版逆向查使用方，得到 A、B、C，C 只处理一次 |
| 新定义能否自动修复旧报告 | 不能。F7 第 3 版只替代第 2 版，旧报告须按新版复核，生成新产物并重新绑定引用 |

图中实线指向所依赖的具体版本，虚线表示其他关系。撤销沿实线反向传播。

```mermaid
flowchart LR
  C[汇总 C1] --> A[结果 A1]
  C --> B[结果 B1]
  A --> F2[定义 F7 v2]
  B --> F2
  F3[定义 F7 v3] -.替代.-> F2
  D[模板定义 D1] -.支持.-> F2
  E[用户纠正 E1] -.反驳.-> F2
  E -.支持.-> F3
```

## 2. 记录身份、内容与使用历史

稳定的 item_id 回答“哪一条记忆”。不可复用的 revision_id 回答“当时看到了什么”。所有可被引用的版本，包括事件、摘要和产物，都有不可变的 object_id。记忆版本直接复用 object_id 作为 revision_id，避免同一对象出现两套引用。

| 建议表 | 关键字段和约束 |
| --- | --- |
| memory_objects | object_id 主键，scope_id、object_kind、state、created_at。统一引用入口，正文只存在类型对应的表中。scope_id 指向宿主管理的范围记录 |
| memory_items | item_id 主键，scope_id、kind、logical_key、variant_key、head_revision_id、lock_version。范围、类型、逻辑键和条件变体联合唯一 |
| memory_revisions | revision_id 主键，item_id、revision_no、body、conditions、valid_from、valid_until、recorded_at、review_due_at、supersedes_id。每条记忆内版本号唯一 |
| memory_sources | source_object_id、revision_id、stance、input_group_id、verification、verified_at、reviewer。相同来源与目标只保留一个当前判定，变更记审计事件 |
| memory_conflicts | left_revision_id、right_revision_id、overlap、state、resolution_ref。按 ID 排序后唯一，禁止自指 |
| context_dependencies | consumer_id、provider_id、kind。两端外键均指向 memory_objects，按使用者、提供者和关系联合去重，另建反向索引 |
| memory_transitions | transition_id、object_id、from_state、to_state、actor、reason_code、operation_id、recorded_at。只追加状态变化，不复制原文 |
| memory_reads | read_id、run_id、attempt_id、request_id、revision_id、stage、reason、token_cost。不同节点分别记使用记录 |
| memory_feedback | feedback_id、target_kind、target_id、kind、evidence_ref、actor、created_at。目标为运行、请求或 read_id。反馈可多次发生，独立核验后才写入证据表 |

沿用原有 runs、node_attempts、memory_events、checkpoints 和 operation_receipts。事件在发布时取得可引用对象 ID。无运行的用户声明使用独立的用户操作对象，禁止伪造运行。摘要和报告用带版本的产物对象，保留来源定位符，不在关系表保存正文。

### 键与版本约束

- 逻辑键由类型决定。偏好按设置项，事实按对象与属性，经验按审核确认的主张主题。正文相似度不能充当主键。
- variant_key 来自规范化条件。模板 v2 与 v3 可以同时存在。修正同一模板的字段定义则创建新版本。两个条件集合部分重叠时，检查是否有相反结论，不能只比较键值。
- head_revision_id 只指向同一条记忆的已发布版本，可为空。候选不替换当前版本。状态由 memory_objects.state 维护，当前可读要求同时满足头指针、生效状态、条件、时间和权限。撤销不自动回退上一版。
- 发布使用预期 lock_version 做并发检查。同一事务封存旧版、切换头指针、写入审计、更新失效版本。新版本不继承旧版的证据等级，逐条重验可复用来源。
- valid_from 和 valid_until 表达事实适用的时间，采用左闭右开区间。recorded_at 表达系统何时获知。回看历史按当时引用的 revision_id 展示，恢复任务则重新判断现在是否允许使用。已删除正文不通过历史重建。

## 3. 关系词典与传播规则

| 关系 | 方向 | 存放位置 | 变化的影响 |
| --- | --- | --- | --- |
| supports 支持 | 原始依据 → 主张版本 | memory_sources | 增减可核验证据，按独立输入组计数 |
| refutes 反驳 | 反例 → 主张版本 | memory_sources | 同条件有效反例使主张暂停，触发反向失效 |
| conflicts_with 冲突 | 版本 ↔ 版本 | memory_conflicts | 仅标记有重叠的争议，未厘清前暂停相关版本。冲突不具传递性 |
| supersedes 替代 | 新版本 → 同一条目的旧版本 | memory_revisions | 保留历史，不能把旧引用自动改指新版 |
| requires 依赖 | 结论 → 必需前提 | context_dependencies | 前提失效则使用者待复核，递归检查下游 |
| derived_from 派生 | 摘要或产物 → 原始材料 | context_dependencies | 来源更正或删除后停止复用，重建产物 |
| related_to 相关 | 条目 ↔ 条目 | P1 按需计算 | 仅作浏览提示，不能传播可信度、权限或失效 |

**证据和依赖的区别**　三个独立来源支持同一主张，撤销一个来源时应重算剩余支持，暂停至复核完成。一个汇总表必须依靠三份输入，任何一份变化都要重新检查汇总表。将两种关系混用会造成过度失效或遗漏。凡产物直接复制来源内容，还须登记派生边，以便删除时清理副本。

只允许经过核验的原始观察或声明作为独立证据。模型摘要和其他经验可以作为依赖，不能相互背书。未知来源组不增加独立实例数。多个节点共享同一来源时，保留全部读取记录，来源组仍只计一次。

## 4. 写入与传播协议

1. **登记**。MM 从宿主绑定的运行和尝试确定范围。拒绝无权读取的端点、跨项目依赖和反向越权引用。运行产物可以依赖获准的项目事实。项目长期内容只能通过审核后的脱敏来源记录引用运行依据，不能借此获得原会话读取权。
2. **连边**。提交产物时绑定实际读取的具体版本。能精确标明依赖时按片段记录，无法区分时保守绑定本次提供的全部引用。添加使用者到提供者的边之前，检查提供者能否沿依赖到达使用者，能到达则拒绝。批内新增边也参与检查。
3. **处理纠正**。以 operation_id 幂等提交。先锁定目标版本，阻断旧版读取并提升相关 context_epoch。对证据变化先找出直接受影响的主张，再以失效主张和原始失效对象为起点，逆向遍历依赖。记录每个受影响对象一次，避免多个路径重复入队。
4. **控制事务大小**。小范围直接标记。大范围先在同一事务设置范围级复核屏障并登记持久作业，期间禁止该范围旧派生内容进入模型；后台分批遍历，完成后再解除屏障。重启时延续屏障。用户全局偏好变化按全局版本检查，内部传播可以跨授权项目，用户界面只展示有权查看的部分。
5. **复核与删除**。从前提到使用者重建。提交时再次验证来源版本，失败则丢弃过时结果。删除先收集影响，再清理正文、复制片段和向量，最后清理敏感的关系及定位符。回执只保留必要的无正文状态。禁止先级联删除边导致遗漏下游。

## 5. 可复核的 SQLite 查询样例

以下是独立的内存演示，使用合成数据验证关系语义。省略生产表的权限、事务、外键和状态管理，不能直接作为迁移使用。示例的所有对象属于同一已授权范围。

```sql
CREATE TABLE deps(consumer TEXT, provider TEXT, PRIMARY KEY(consumer,provider));
CREATE INDEX deps_reverse ON deps(provider,consumer);
CREATE TABLE sources(rev TEXT, origin TEXT, input_group TEXT, stance TEXT, verified INTEGER);
INSERT INTO deps VALUES ('A1','F7v2'),('B1','F7v2'),('C1','A1'),('C1','B1'),('A2','F7v3');
INSERT INTO sources VALUES ('F7v2','D1','G1','support',1),
 ('F7v2','D1-copy','G1','support',1),('F7v2','E1','G2','refute',1);

-- 从旧定义反查影响，UNION 按对象去重
WITH RECURSIVE affected(id) AS (
  VALUES ('F7v2') UNION
  SELECT d.consumer FROM deps d JOIN affected a ON d.provider=a.id
)
SELECT id FROM affected WHERE id <> 'F7v2' ORDER BY id;

-- 统计独立支持和反例，调用方须另行检查适用条件
SELECT stance, count(DISTINCT input_group) FROM sources
 WHERE rev='F7v2' AND verified=1 GROUP BY stance ORDER BY stance;

-- 拟增加 F7v2 依赖 C1，沿 C1 的已有前提检查是否会成环
WITH RECURSIVE ancestors(id) AS (
  VALUES ('C1') UNION
  SELECT d.provider FROM deps d JOIN ancestors a ON d.consumer=a.id
)
SELECT EXISTS(SELECT 1 FROM ancestors WHERE id='F7v2') AS reject_cycle;
```

预期得到 A1、B1、C1 各一次，A2 不受影响。支持和反例各一组。最后返回 1，拒绝成环。

## 6. 是否引入知识图谱

分三个独立决策。P1 需要显式的版本与依赖图。若用户经常需要按实体追问“同一个模板有哪些别名、哪些项目使用它的不同版本”，再评估实体层。只有现有查询经过优化仍达不到预算时，才评估图数据库。引入实体层并不要求替换存储。

| 实际需求 | 首选路径 | 升级信号 |
| --- | --- | --- |
| 按键读取最新偏好或事实 | 联合唯一键与头指针 | 缺少稳定的对象标识时先治理命名 |
| 查证据、反例、依赖和撤销范围 | 关系表、双向索引、递归查询 | 高扇出或长链导致撤销积压，基准测试定位为遍历瓶颈 |
| 跨材料识别同一对象及别名 | 先人工维护小型实体与别名表 | 在固定问答集上，实体消歧能持续减少漏召回，且审核成本可接受 |
| 频繁探索未知长度的多类型路径 | 先在授权数据上测实际查询 | 关系库优化后仍超出延迟或资源预算，图投影实测明显改善 |

评测使用链式、星形、菱形和多项目混合数据，记录查询 P95、最慢撤销完成时间、写入阻塞、内存和越权数。先确认查询结果一致且越权为零，再比较性能。当前尚无生产规模基准，不能据此宣称 SQLite 的容量上限。

若未来采用图数据库，优先由 SQLite 事务内的变更日志增量构建可重建的只读图投影。投影返回候选 ID，最终读取仍由 MM 校验权限和版本。投影落后时不得用于撤销裁决或恢复已删除正文。
