# 技能卡加载顺序设计

> 专题设计，运行入口见架构说明。 [返回文档索引](../README.md)

本文描述技能库（`agent/skill_library/`）当前如何决定「哪张卡、在什么时候、以什么形态」被注入
到 agent 的上下文里。实现见 [`agent/skills.py`](../../agent/skills.py) 与
[`agent/team.py`](../../agent/team.py)。

## 1. 一张卡的三根轴

每张卡（`agent/skill_library/**/*.md`）带 frontmatter，其中三根轴决定它怎么被加载：

| 字段 | 含义 | 取值 | 来源 |
|---|---|---|---|
| `kind` | 性质/来源 | `method` / `reference` / `harvested` | 子目录（methods/reference/harvested） |
| `stage` | **加载生命周期** | `brief` / `index` / `search` | frontmatter，缺省由 kind 推导 |
| `domain` / `phase` | 方向 / 角色分支 | 13 方向、lead/recon/expert/… | frontmatter，用于筛选与分派 |

`domain`/`phase` 只用于**页面筛选**和**分派**，不直接影响加载顺序。真正决定加载的是 `stage`。

## 2. stage：加载生命周期的三档

| stage | 加载形态 | 默认由 kind 推导 |
|---|---|---|
| `brief` | 节点启动时**正文全文内联**进 prompt（角色剧本/清单） | method |
| `index` | 只进**一行索引**（name / id / description） | reference |
| `search` | **不进 prompt**，只在 `search_role_skill` 命中时读全文 | harvested |

单卡可用 frontmatter 的 `stage` 覆盖默认值（例如把某张参考卡也内联成 `brief`）。

## 3. 注入顺序（prompt 内的先后）

### 3.1 工作角色节点 — `agent/team.py:_run_node`

角色节点启动时，把「本角色绑定的技能」按以下顺序拼进 `role_system`：

1. 基础 system + `[团队协作]`（角色名/职责）+ `[求助规则]`
2. **`[你的技能剧本]`** —— `skills.playbook()`，所有 `stage=brief` 卡的正文全文内联
3. 角色边界规则（recon 侦察边界 / explorer 推演边界 / harvest 收割规则 / ctf2 / reporter 要求）
4. **`[你的技能索引]`** —— `skills.index()`，所有 `stage=index` 卡的一行条目
5. JSON 输出约束

即：**剧本（brief）在最前、参考卡目录（index）在后**，`search` 卡完全不出现。

### 3.2 团队长计划 — `agent/team.py` 计划阶段

团队长用 `skills.briefing()`，顺序与 worker 相反：**索引在前、剧本在后**——先给参考卡目录
（hello-ctf 技能树/分类总表），再内联 `lead-method` 剧本。团队长只绑一张 brief 卡，影响很小。

### 3.3 子规则

- `index()`：只取 `stage=index` 的卡，按 `name` 字母序；总量超 `MAX_INDEX_CHARS`（6000）截断并注明「用检索读取」。
- `playbook()`：只取 `stage=brief` 的卡，按库内路径序；单卡预算 `max(400, 剩余)`，总额 4000。
- `search` 卡：不占任何注入预算。

## 4. 按需检索 `search_role_skill`

- 检索范围：该角色绑定的**全部**卡（brief + index + search，不区分 stage）。
- 排序：idf 加权 × 字段权重（`name`/`id`/`tags` ×6 > `description` ×3 > `body` ×1），
  只有命中「有区分度的词」才作为结果，相对阈值 0.3，最多 3 张，正文按余量截断。
- `search` 卡就是靠这个工具在需要时被按关键词拉出来。

## 5. 为什么这么分

- **brief 必须常驻内联**：角色不看自己的剧本（工作法/清单）就会乱做。
- **index 只给目录**：参考卡全内联会爆 context，一行索引让模型「知道有这张卡」即可。
- **search 不进 prompt**：留给「只按需检索、不占注入预算」的卡。原「实战累积」收割卡已从技能库
  迁出，改由**记忆系统**（`agent/memory.py` 的 `lessons` 表 + `recall_lesson`）管理——它们是
  情景经验而非稳定技能，不再挤占索引。

## 6. 与配置页的边界

`stage` 是 agent 的**运行时加载行为**（且随题目变化：每道题实际用到的卡不同），所以
「团队与技能」配置页只把它当**分类**用于筛选查看，不展示「某角色加载多少张 brief/index/search」
这类运行时分布——后者只在任务执行里才有意义。
