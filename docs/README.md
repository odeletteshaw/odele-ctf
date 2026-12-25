# 项目文档

从 [运行架构](architecture.md) 确认入口和模块职责。安装与启动见 [项目首页](../README.md)，开发约定见 [CLAUDE.md](../CLAUDE.md)，规划见 [路线图](../ROADMAP.md)。

## 专题设计

**[记忆系统 P1 设计与工程交接](design/memory-p1-handoff.md)** 汇总七份设计、现场状态、验证范围和未完成项。项目暂停在 R3，原站仍使用旧版记忆库。

[会话凭据、重试与环境清理](design/session-credentials.md) 说明 SQLite 迁移、凭据匹配、重启恢复和离线验证。

[P1 工程实施计划与 v1 契约](design/memory-engineering.md) 提供可执行 DDL、副本迁移、Python 接口及测试入口。

**记忆系统从[统一架构、P1 范围与迁移方案](design/memory-p1.md)开始阅读。** 以下七份专题提供具体规则。

[记忆系统设计草案](design/memory-system.md) 说明运行恢复、跨会话长期记忆、来源追踪和分期验收。[长期记忆专题](design/long-term-memory.md) 说明什么值得保存、何时召回以及如何核验。

[Memory Manager 与多 Agent 协作](design/memory-manager.md) 说明进程通信、节点可见范围、并发提交与撤销。

[记忆数据模型与关联关系](design/memory-data-model.md) 说明版本、证据、依赖传播和知识图谱选型。

[记忆形成机制](design/memory-consolidation.md) 说明任务证据如何形成候选，以及新增、合并、修正和废弃的判断规则。

[记忆召回引擎](design/memory-retrieval.md) 说明混合检索、排序、上下文组装和预算分配。

[记忆评测与反馈](design/memory-evaluation.md) 说明配对实验、失败归因、反馈处理与发布门槛。
