# 团队编排 v2 设计（评审稿）

## 1. 背景与动机

当前 `agent/team.py` 的链路是：**团队长 → 单一信息收集员 → 方向专家 →（升级一轮）→ 收割/报告**。
问题：

1. 信息收集员是**单一角色**，实际侦察要覆盖 web/forensics/crypto/reverse 等很多方向，一个角色做不深。
2. 侦察事实到专家之间缺一层「**把事实推演成攻击面假设**」的角色，团队长既要做经理、又要当技术分析。
3. 专家解题是**串行跑完才回传**的；专家解一半发现「这其实是别的方向」时，只能等它跑完，浪费预算。
4. 通话池的 result 消息被截断到 800 字符，且 markdown 没渲染（后者已修）。

## 2. 目标角色体系

在 `backend/team.py` 的 `DEFAULT_TEAM` 上扩展：

| kind | 角色 | 职责 | 是否用工具 |
|---|---|---|---|
| `lead` | 团队长 | **经理**：判断大类、派方向、重规划、汇总 | 否 |
| `recon` | 方向侦察员（每方向一个） | 摸清事实 + 列清单，**不做利用** | 只读/探测 |
| `explorer` | 探索者（新增） | 把侦察事实推演成**攻击面假设**，不做真正解题 | 否（可读技能） |
| `expert` | 方向专家（每方向一个） | 只对探索者给的**假设做验证**，真解题 | 是 |
| `harvest` | 知识收割员 | 收割经验 | 是 |
| `reporter` | 报告收集员 | 写题解 | 否 |

**方向侦察员**：`recon-web / recon-forensics / recon-crypto / recon-reverse / recon-misc / recon-pwn`，
替代单一 `recon`。每个绑定该方向的侦察技能，职责沿用现有「只摸清不利用」边界。

**探索者**：单一 `explorer`（不按方向分），输入全部侦察事实，输出分假设的攻击面清单，例如：
- 「`/api.php` 的 `score` 字段直接进 SQL，疑似 SQLi」
- 「前端 `app.js` 被 obfuscator.io 混淆，疑似 flag 硬编码或 XHR 伪造」
- 「附件 36 位纯数字、能被 4 整除，疑似中文电码」
每一条假设标注置信度和建议的验证方向专家。

## 3. 编排流程（目标状态机）

```
团队长初始计划（判断大类，派 1~2 个方向侦察员）
   → 方向侦察（事实清单）
   → 探索者（攻击面假设清单）
   → 团队长重规划（按假设派方向专家验证）
   → 专家解题 ──┬── 解出 flag → 收割 → 报告
                └── 中途发现新线索 → report_finding 上报
                        → 团队长中断当前专家 → 重规划（派新方向专家/侦察/探索）
                        → 循环（最多 N 轮）
```

与现状的差异：
- 侦察从「单一角色一次」变成「按大类派对应方向侦察员」。
- 侦察之后、专家之前，插入「探索者」节点。
- 专家解题从「跑完回传」变成「**可中断的中途回传**」。

## 4. 关键机制设计

### 4.1 探索者节点

- `kind="explorer"`，工具集 = `search_role_skill` + `search_knowledge`（只读技能库，不碰目标）。
- 输入 = 所有已完成侦察节点的 `outputs` + `traces`。
- 输出 = 假设清单（编号、假设、置信度、建议验证的方向专家）。
- 团队长重规划时把这个清单作为 prior，按假设派专家。

### 4.2 中途回传（可中断）

给专家节点加一个工具 `report_finding`：

```
name: report_finding
参数: { finding: 发现的新线索/疑似方向, evidence: 证据 }
```

机制：
1. 专家发现新方向线索时调用 `report_finding`，handler 把 finding 存进一个共享槽并 emit
   `{"type": "finding", "node": ..., "text": ...}`。
2. `run_loop` 增加可选 `should_stop` 回调：每轮循环后检查；专家节点传入
   `should_stop=lambda: 收到 finding`。
3. 一旦收到 finding，`run_loop` 提前返回；`execute` 循环捕获该 finding，**中断当前专家**，
   把 finding 连同已完成结果交给团队长 `replan`。
4. 团队长重规划：可派新方向专家接力、或补侦察、或再探索。

要点：
- `report_finding` 是**能力不是解法**（它不解题，只上报线索）。
- 中断是「优雅提前返回」，不是杀进程；专家当前轮的工具结果照常落盘到 trace。
- 需要给「中断次数」设上限（如最多 3 次），防止专家反复上报空线索把预算耗光。

### 4.3 团队长职责收敛

团队长 prompt 收敛为「经理」：
- 判断大类、派方向侦察员、按探索假设派专家、按 finding 重规划。
- 不再被要求自己推演技术细节（那是探索者的活）。

## 5. 展示修复

1. ✅ markdown 渲染：`MessageBubble` 已改用 `ReactMarkdown` + `remark-gfm`（本轮已改）。
2. ⏳ result 截断：`execute` 里 result 消息 `_summary_text(final_text, 800)` 放宽到
   3000（或改为展示完整 `final_text`，前端做折叠）。待定：截断阈值。

## 6. 改动清单（文件级）

| 文件 | 改动 |
|---|---|
| `backend/team.py` | `DEFAULT_TEAM` 加方向侦察员 + `explorer`；`VALID_KINDS` 加 `explorer` |
| `agent/team.py` | `_run_node` 加 explorer/recon 方向分支；`run_loop` 加 `should_stop`；`execute` 加中断与 finding 处理；编排流程插入探索者阶段 |
| `agent/tools/` | 新增 `report_finding` 工具（或挂在 team.py 内联） |
| `agent/loop.py` | `run_loop` 签名加 `should_stop` |
| `frontend/src/pages/SessionPage.jsx` | markdown（已改） |
| `CLAUDE.md` | 团队阶段描述同步 |

## 7. 风险与待确认

1. **探索者会不会变成「只说不做」的空转层**？——探索者不碰目标、只读技能库，成本低；但它
   给的假设质量决定后续专家是否命中。需要离线测试验证它对真实题能产出「方向正确」的假设。
2. **中途中断的边界**：中断当前专家会丢掉它未完成的工作，但 trace 保留，重规划时可用。
   需确认中断后原专家节点是标记为 `cancelled` 还是保留部分结果。
3. **result 截断阈值**：3000 字符够不够？还是改为完整 + 前端折叠？
4. **方向侦察员粒度**：6 个方向够吗（web/forensics/crypto/reverse/misc/pwn）？还是要覆盖
   ai/cloud/blockchain 等？

## 8. 建议实施顺序

1. 先加「探索者」+ 方向侦察员（纯增量，风险低）。
2. 再加中途回传（改 run_loop/execute，风险中）。
3. 最后收敛团队长 prompt + 展示修复。

先跑离线测试（`agent/test_team_offline.py`）验证探索者 + 方向侦察对 benchmark 题不回归。
