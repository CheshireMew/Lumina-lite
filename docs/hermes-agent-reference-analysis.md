# Hermes Agent 参考结论

Hermes Agent 仅是外部架构参考，不是 Lumina Lite 的待迁移主线。早期详细分析已归档到 `archive/legacy_architecture_docs/hermes-agent-reference-analysis.md`。

Lumina Lite 只吸收以下通用机制：

- 结构化任务说明与真实工具结果。
- 可取消、可观察的后台任务生命周期。
- 清晰的权限边界和工作区约束。
- 可追溯的事实来源与记忆整理。

明确不迁移：

- 多聊天入口或多 Agent 人格入口。
- 角色生成与任务路由两套模型链路。
- Web 服务、数据库、向量库、Vision 或 embedding 主线。
- 把 CLI 原始推理、日志或工具噪声直接展示为角色语言。

任何参考机制进入项目时，都必须落到现有 `CompanionRuntime`、`RoleHarness`、`MemoryService` 或 `AgentRuntimeService` 边界内。
