# Crypto · 独立验证设计与现行流程

[题型索引](../../../docs/design.md) · [Worker 事件](../../../docs/design/worker.md)

## 独立验证重构方案

**设计目标，尚未实施。** Crypto 自行决定输入准入、角色与节点、技能卡、工具范围、上下文、证据要求和最终判定。共享层只提供运行服务。接口与状态含义见[公共契约](../../../docs/design/category-verification.md)。

### 现有实现与差距

[verify_session](workflow.py#L30) 已独立调用标准库进行已知答案校验，但同时承担平台读取和文案生成。Worker 与两个团队 API 各有专用旁路。本地 CLI 的历史评测与控制台向量校验是不同契约。

### 目标调用链

`VectorInput → receive → parse → parameters → decode → verify → VectorResult`

继续限定为单份已知答案向量的一致性验证。由平台适配器传入受控文档引用，手动和本地增加同一套向量入口。保留当前 verification.py 作为纯函数实现，展示角色仅生成阶段事件，无模型、技能库或团队依赖。

**判定规则。** match 映射 passed，mismatch 映射 failed，invalid 和 error 保持区分。保留细分 verdict 供旧 UI 使用；向量通过只表明输入与给定摘要一致，保持平台未确认的独立状态。旧 CLI 的其它任务不自动视作已验证向量。

### 文件与迁移顺序

1. 在本目录新增 `pipeline.py`，实现 prepare 和 verify，分别接收不可变请求与受限运行接口。现有 [workflow.py](workflow.py) 保留为迁移期适配入口。CLI、手动、平台输入分别做来源转换，同一规则版本共用本题型判定。
2. 新增 `policy.py` 管理本题型的步骤、依赖、节点可见字段及能力范围。先保留 verify_session 兼容外观，抽离 read_platform 与报告拼接，避免重复取题。用新结果包装旧 Verification。确认直接调用与控制台输出一致后，再移除团队接口中的专用判断。
3. 新增 `verdict.py`，仅消费已核对的本次证据和可选平台回执，返回带原因及证据引用的 VerificationResult。对照旧路径离线复算后按来源切换。新路径异常时显式返回错误，禁止自动重跑旧流程。

### 与独立记忆系统的边界

建议用 `vector_ref → format_check → comparison` 作为可恢复的粗粒度步骤。它们属于检查点清单，条件角色仍由本题型内部调度。新增 `memory_policy.py` 只声明字段白名单、失效条件及允许用途，宿主负责签发和收回授权。详见[独立记忆系统](../../../docs/design/category-verification.md#独立记忆系统)。

校验器完全不使用长期召回或模型建议。仅保存匿名输入版本、校验规则版本和结果引用，不写入消息、摘要或密钥。向量或编码变化后重新做完整一致性检查，绝不从记忆复用判定。

### 检查点失效示例

同一目标下，宿主按下表登记产物引用。下表假设旧运行的三步均已确认，且能精确定位变更范围。

| 步骤 | 产物引用指向 | 变更与复核范围 |
| --- | --- | --- |
| `vector_ref` | 匿名向量版本 | 输入整体替换，三步均复核 |
| `format_check` | 格式检查记录 | 输入字段约束变化，复核本步及后续步骤 |
| `comparison` | 一致性判定 | 仅修改结果记录格式，复核末步 |

[检查点接入与离线验收](../../../docs/design/category-verification.md#检查点接入与离线验收)使用这组三步名称验证恢复、重试和中断。宿主仍须核实引用可读且来源有效；该测试不验证题型业务结论。

### 新增验收条件

拟新增 `test_verification_contract.py`。复用已知答案、错误编码、重复键和缺失文件测试。关闭记忆或更换团队名单不改变 verdict。平台文档只读取一次，流程不产生提交操作。

同时验证未接入记忆时可以独立完成新任务，已撤销的来源不能用于恢复，验证函数不读取其他题型状态。下方现有测试不能替代这些待实现的验收用例。

---

## 现行实现与调试

以下函数、断点与测试对应当前代码。迁移完成前，排查线上或本地行为以本节为准。

### 入口与调用链

控制台 [Worker](../../../backend/worker.py) 的 _run_session → workflow_for → [verify_session](workflow.py) → step → [receive → parse → parameters → decode → verify](verification.py) → Verification → writeup → status。此处只核对已提供的消息与期望摘要，不经过通用 solve。平台输入先经过 crypto-fetch，在临时目录中读取材料。

### 建议断点

| 源码位置 | 函数 | 暂停后检查 |
| --- | --- | --- |
| [workflow.py:39](workflow.py#L39) | `step` | 按 key 定位当前阶段。InvalidVector 对应阶段 end 并附摘要，意外异常才发送阶段 error |
| [verification.py:26](verification.py#L26) | `receive` | 核对输入来源数量。附件限一份普通 JSON 或 TXT 文件，最大 256 KiB，平台附件还要检查根目录 |
| [workflow.py:75](workflow.py#L75) | `verify_session` | parse 已完成，检查字段集合。parameters 检查算法和期望摘要长度 |
| [workflow.py:78](workflow.py#L78) | `verify_session` | 检查解码后字节数。编码失败时不会命中此处 |
| [verification.py:110](verification.py#L110) | `verify` | 标准库计算摘要并执行一致性比较，只记录布尔结果 |
| [workflow.py:86](workflow.py#L86) | `verify_session` | 核对 verdict 和已完成步骤 notes。校验结果为 match、mismatch、invalid 时 Worker 均发 needs_human，error 才发 error |

### 离线复现

在 odele-ctf 根目录执行。需要单步时，将 `-m unittest` 替换为 `-m pdb -m unittest`，输入 `b agent/categories/crypto/workflow.py:39`，再输入 `c`。

```sh
ODELE_DB=:memory: .venv/bin/python -m unittest agent.categories.crypto.test_verification
```

[VerificationTests](test_verification.py) 以同一消息的 UTF-8、hex、Base64 表示检查 match，末尾增加空格应为 mismatch。重复键或错误长度应为 invalid，且不出现 crypto-verify。详情页应读取 verification 与 verification_summary。此文仅覆盖控制台的功能验证。

### 控制台手动任务与平台任务

与本地评测的区别在于验证对象。控制台核对单份已知答案向量，没有本地题单的随机答案判分。两个入口在 [Worker](../../../backend/worker.py#L95) 提前返回，不进入 build_task、prepare_platform 或 run_team。参见[控制台公共调用链](../../../docs/design.md#控制台公共调用链)。

#### 手动提交

doManual → POST /api/manual → manual_solve → Session.start → _run_session → verify_session → crypto-input。首页识别去空白后以左花括号开头的 JSON 时按原文传递，不提取路径。选择附件输入时检查请求中 attachments 的数量。手动 receive 直接读输入，不经过通用附件准备。

#### 平台任务

doStart → POST /api/autosolve/start → _step_slot → Session.start → verify_session → crypto-fetch → read_platform → crypto-input。临时目录在读取输入后退出，后面的格式检查接收已读入的文本。此处按请求方向 crypto 进入独立流程，普通平台的 platform_direction 不会把其它槽位改派给此验证器。

#### 关键断点

| 位置 | 检查项 |
| --- | --- |
| [workflow.py:72](workflow.py#L72) | 手动输入从这里进入 receive，确认描述和附件没有同时提供两份向量 |
| [workflow.py:54](workflow.py#L54) | read_platform 设置 documents_only，使用当前临时目录 |
| [workflow.py:56](workflow.py#L56) | 获取失败或缺少 challenge_id 时转 invalid，跳过格式检查 |
| [workflow.py:69](workflow.py#L69) | 平台 receive 多传 root，限定附件来源 |
| [workflow.py:74](workflow.py#L74) | 两条正常路径汇合，按 input → format → parameters → decode → verify 核对阶段 |
| [worker.py:96](../../../backend/worker.py#L96) | 先发 writeup，再发 status。match 也显示 needs_human，具体结果看 verification |

[验证测试](test_verification.py) 同时覆盖无团队、附件边界和临时目录清理。可在项目根目录单独对照两条输入路径。

```sh
ODELE_DB=:memory: .venv/bin/python -m unittest \
  agent.categories.crypto.test_verification.VerificationTests.test_manual_files \
  agent.categories.crypto.test_verification.VerificationTests.test_platform_attachment_and_cleanup
```

### 团队编排与上下文

本方向的角色名用于展示校验步骤。界面上的“技能”来自 step 的 skill 字符串，执行内容由 Python 函数决定。整个流程不查询成员名单、不读 material_skills 或团队技能库、不绑定模型工具。更改团队成员不会改变下表的执行顺序。

| 阶段与调用位置 | 展示角色 | 绑定函数 | 传给下一步的数据 |
| --- | --- | --- | --- |
| [crypto-fetch](workflow.py#L68) | 平台接题员 | read_platform | 仅平台请求执行，更新 ctx 中的题面与附件引用 |
| [crypto-input](workflow.py#L69) | 输入登记员 | receive | 平台读取任务目录，手动分支从[第 72 行](workflow.py#L72)读取，均返回文本 |
| [crypto-format](workflow.py#L74) | 格式检查员 | parse | 将文本转为单个 doc |
| [crypto-parameters](workflow.py#L75) | 参数检查员 | parameters | 保存 constructor 和 expected 供最后一步使用 |
| [crypto-decode](workflow.py#L77) | 编码检查员 | decode | 从同一 doc 得到消息字节 |
| [crypto-verify](workflow.py#L78) | 一致性验证员 | verify | 布尔值映射到 match 或 mismatch |

#### 从团队接口调试

控制台由 Worker 直接调用 verify_session。若测试直接调用 [run_team](../../team.py#L1183) 或 [run_team_legacy](../../team.py#L589)，两者都提前转到 [_verification_outcome](../../team.py#L561) → verify_session → step。适配器把 user 作为 description，保留 ctx 其他字段，收集 role 事件形成 timeline，返回 plan 为 verification 的 TeamOutcome。此入口不会生成普通团队计划。

- 在 [workflow.py:35](workflow.py#L35) 核对 role_id 与 node 相同。第 37 行发出的 stage 消息是步骤说明。
- 在 [workflow.py:39](workflow.py#L39) 检查 key、fn 的名称和参数类型。结果直接经局部变量传递，notes 只记录成功的步骤说明。
- 在 [workflow.py:41](workflow.py#L41) 区分无效输入的 end 和意外异常的 error。前者也会中止后续步骤，最终判定以 verdict 为准。

在项目根目录运行两种团队入口和跳过规划器的回归测试。

```sh
ODELE_DB=:memory: .venv/bin/python -m unittest \
  agent.categories.crypto.test_verification.VerificationTests.test_both_team_apis_bypass_planner \
  agent.test_category_stages.CategoryStages.test_crypto_never_uses_common_planner
```
