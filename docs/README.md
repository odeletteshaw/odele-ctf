# 项目文档

从 [运行架构](architecture.md) 确认入口和模块职责。安装与启动见 [项目首页](../README.md)，开发约定见 [CLAUDE.md](../CLAUDE.md)，规划见 [路线图](../ROADMAP.md)。

调试时从[模块与流程调试指南](design.md)按症状定位，或直接查看[页面与配置](design/console.md)、[会话与恢复](design/sessions.md)、[Worker 事件](design/worker.md)、[记忆管理](design/memory-console.md)。

## 专题设计

**[记忆系统续做计划 R3→R6](design/memory-r3-r6.md)** 从 R3 继续的解冻计划、阶段拆解与 R3 单 Agent 最小闭环分步。

**[生产库切换到 P1 操作手册](design/memory-cutover-runbook.md)** 真实控制台从 legacy 切到 P1 的迁移、对账、切换、回退清单（R6 发布范畴，需单独拍板）。

**[记忆系统 P1 设计与工程交接](design/memory-p1-handoff.md)** 汇总七份设计、现场状态、验证范围和未完成项。项目暂停在 R3，原站仍使用旧版记忆库。

[独立题型验证与记忆系统接入方案](design/category-verification.md)说明目标边界、结果协议、记忆授权、迁移与回退。各题型的具体方案见[题型索引](design.md#题型内部流程)。

[会话凭据、重试与环境清理](design/session-credentials.md) 说明 SQLite 迁移、凭据匹配、重启恢复和离线验证。

[P1 工程实施计划与 v1 契约](design/memory-engineering.md) 提供可执行 DDL、副本迁移、Python 接口及测试入口。

**记忆系统从[统一架构、P1 范围与迁移方案](design/memory-p1.md)开始阅读。** 以下七份专题提供具体规则。

[记忆系统设计草案](design/memory-system.md) 说明运行恢复、跨会话长期记忆、来源追踪和分期验收。[长期记忆专题](design/long-term-memory.md) 说明什么值得保存、何时召回以及如何核验。

[Memory Manager 与多 Agent 协作](design/memory-manager.md) 说明进程通信、节点可见范围、并发提交与撤销。

[记忆数据模型与关联关系](design/memory-data-model.md) 说明版本、证据、依赖传播和知识图谱选型。

[记忆形成机制](design/memory-consolidation.md) 说明任务证据如何形成候选，以及新增、合并、修正和废弃的判断规则。

[记忆召回引擎](design/memory-retrieval.md) 说明混合检索、排序、上下文组装和预算分配。

[记忆评测与反馈](design/memory-evaluation.md) 说明配对实验、失败归因、反馈处理与发布门槛。

[技能卡加载](design/skill-card-loading.md) 说明角色绑定、索引和按需读取。运行时会读取的技能卡仍放在 agent/skill_library 下。

## 历史设计

| 原稿 | 阅读时注意 |
| --- | --- |
| [任务构建](archive/taskbuilder-design.md) | 统一入口是当时的目标，方向评测仍有独立入口 |
| [团队编排 v2](archive/team-v2-design.md) | 分阶段方案，当前控制流见 run_team |
| [角色执行模型](archive/team-subagent-model.md) | 区分角色调用与会话子进程 |
| [CTF2 角色](archive/ctf2-role-design.md) | 早期平台接入提案，含待确认内容 |

## 记录

[Web 退化排查基线](records/web-baseline.md) 记录证据和验证范围。[ezlogin](records/ezlogin.md) 是单题笔记。

维护时将现行行为写在架构说明，专题方案放入 design，已替代的方案移入 archive。实验或单题记录放入 records，注明入口、环境和未验证项。
