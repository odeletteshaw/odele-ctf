# 团队编排 v2 设计（评审稿 v2）

## 1. 背景与动机

当前 `agent/team.py` 的链路是：**团队长 → 单一信息收集员 → 方向专家 →（升级一轮）→ 收割/报告**。
问题：

1. 信息收集员是**单一角色**，侦察要覆盖所有方向，一个角色做不深。
2. 侦察事实到专家之间缺一层「**把事实推演成攻击面假设**」的角色，团队长既要做经理、又要当技术分析。
3. 专家解题是**串行跑完才回传**的；专家解一半发现「这其实是别的方向」时，只能等它跑完。
4. 通话池的 result 消息被压缩空白 + 截断，且 markdown 没渲染（**已修复**）。

## 2. 目标角色体系

在 `backend/team.py` 的 `DEFAULT_TEAM` 上扩展：

| kind | 角色 | 职责 | 是否用工具 |
|---|---|---|---|
| `lead` | 团队长 | **经理**：判断大类、派方向、重规划、汇总 | 否 |
| `recon` | 方向侦察员（**覆盖全部 13 方向**） | 摸清事实 + 列清单，**不做利用** | 只读/探测 |
| `explorer` | 探索者（新增） | 把侦察事实推演成**攻击面假设**，不做真正解题 | 否（可读技能） |
| `expert` | 方向专家（每方向一个） | 只对探索者给的**假设做验证**，真解题 | 是 |
| `harvest` | 知识收割员 | 收割经验 | 是 |
| `reporter` | 报告收集员 | 写题解 | 否 |

**方向侦察员**：覆盖 `DIRECTION_LABELS` 的全部 13 方向
（web/crypto/misc/forensics/pwn/reverse/ai/cloud/blockchain/ics/iot/ir/pentest），
每个一个 `recon-<direction>`，替代单一 `recon`。职责沿用「只摸清不利用」边界。
`ir`/`pentest` 是方法论而非题型，侦察员仍保留（对应蓝队/渗透视角的侦察）。

**探索者**：单一 `explorer`（不按方向分），输入侦察事实，输出攻击面假设清单，例如：
- 「`/api.php` 的 `score` 字段直接进 SQL，疑似 SQLi，置信高，建议 crypto 外派 web 专家」
- 「前端 `app.js` 被 obfuscator.io 混淆，疑似 flag 硬编码，建议 reverse 专家」
- 「附件 36 位纯数字、能被 4 整除，疑似中文电码，建议 crypto 专家」
每条假设标注置信度 + 建议验证的方向专家。

## 3. 编排流程（目标状态机，分三阶段演进）

### 阶段 1（串行，先落地）

```
团队长初始计划（判断大类，派 1~2 个方向侦察员）
   → 方向侦察（事实清单）
   → 探索者（批量推演攻击面假设清单）
   → 团队长重规划（按假设派方向专家验证）
   → 专家解题 ──┬── 解出 flag → 收割 → 报告
                └── 中途 finding → 中断保留部分结果 → 团队长重规划 → 循环
```

### 阶段 2（多专家并行）

团队长一次派 **2~3 个专家**，线程池并发验证不同假设/线索（互不依赖时）。专家结果
照常汇总给团队长重规划。这是「并行」里收益最大、实现最简单的一步。

### 阶段 3（探索-解题流水线，最终态）

侦察完成后，**探索者与专家同时启动**：
- 团队长先按大类派 1~2 个「最可能」的专家开解（不等探索者）；
- 探索者并行推演完整假设清单，每产出一个高置信假设就 emit，团队长据此**动态追加**专家；
- 专家中途 finding 回传给探索者（纳入推演）和团队长（重规划）。

这是生产者-消费者模型，实现最复杂，放在最后。

## 4. 关键机制设计

### 4.1 探索者节点

- `kind="explorer"`，工具集 = `search_role_skill` + `search_knowledge`（只读技能库，不碰目标）。
- 输入 = 所有已完成侦察节点的 `outputs` + `traces`。
- 输出 = 假设清单（编号、假设、置信度、建议验证的方向专家）。
- 团队长重规划时把这个清单作为 prior，按假设派专家。

### 4.2 中途回传（可中断，保留部分结果）

给专家节点加一个工具 `report_finding`：

```
name: report_finding
参数: { finding: 发现的新线索/疑似方向, evidence: 证据 }
```

机制：
1. 专家发现新方向线索时调用 `report_finding`，handler 把 finding 存进共享槽并 emit
   `{"type": "finding", "node": ..., "text": ...}`。
2. `run_loop` 增加可选 `should_stop` 回调：每轮循环后检查；专家节点传入
   `should_stop=lambda: 收到 finding`。
3. 一旦收到 finding，`run_loop` 提前返回；`execute` 捕获 finding，**中断当前专家**，
   把 finding 交给团队长 `replan`。
4. **中断的专家节点保留部分结果**：`outputs[node_id]` 与 `traces[node_id]` 照常落盘，
   节点状态标记为 `interrupted`（而非 cancelled/失败），重规划时可引用其部分成果。

要点：
- `report_finding` 是**能力不是解法**（不解题，只上报线索）。
- 中断是「优雅提前返回」，不是杀进程；当前轮工具结果照常保留。
- 「中断次数」设上限（如 3 次），防止专家反复上报空线索耗光预算。

### 4.3 团队长职责收敛

团队长 prompt 收敛为「经理」：判断大类、派方向侦察员、按探索假设派专家、按 finding 重规划。
不再被要求自己推演技术细节（那是探索者的活）。

## 5. 展示修复（已定案）

1. ✅ markdown 渲染：`MessageBubble` 用 `ReactMarkdown` + `remark-gfm`（已改）。
2. ✅ result 不再压缩空白截断：`_clip_text` 保留换行（已改）。
3. ⏳ **完整展示 + 前端折叠**：result 消息直接展示完整 `final_text`（不再截断），
   前端对长消息默认折叠（如超过 500px 高度显示「展开全部」按钮）。后端去掉 `_clip_text`
   的 3000 上限，前端 `MessageBubble` 加折叠。

## 6. 改动清单（文件级）

| 文件 | 改动 |
|---|---|
| `backend/team.py` | `DEFAULT_TEAM` 加 13 个方向侦察员 + `explorer`；`VALID_KINDS` 加 `explorer` |
| `agent/team.py` | `_run_node` 加 explorer/recon 方向分支；`run_loop` 加 `should_stop`；`execute` 加中断保留 + finding 处理 + 阶段 2 多专家并行；编排插入探索者阶段 |
| `agent/tools/` | 新增 `report_finding` 工具 |
| `agent/loop.py` | `run_loop` 签名加 `should_stop` |
| `frontend/src/pages/SessionPage.jsx` | 长消息折叠 |
| `CLAUDE.md` | 团队阶段描述同步 |

## 7. 实施顺序（已确认）

1. **阶段 1**：方向侦察员（13 方向）+ 探索者（串行）+ 中途回传（保留部分结果）。
2. **阶段 2**：多专家并行（线程池）。
3. **阶段 3**：探索者-专家流水线（动态派专家）。
4. 展示：完整 + 折叠。
5. 每阶段先跑离线测试（`agent/test_team_offline.py`）确认对 benchmark 不回归。
