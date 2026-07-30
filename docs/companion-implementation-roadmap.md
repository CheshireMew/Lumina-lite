# Lumina Lite 实现状态与后续顺序

本文只记录当前主线的验收状态和后续顺序。历史路线图已归档到 `archive/legacy_architecture_docs/`。

## 已建立的边界

- 单一 `CompanionRuntime` 与单一 `RoleHarness`。
- `ConversationTurnEnvelope` 统一普通聊天、澄清、任务、任务控制和异步 Runtime event。
- 有预算且可追溯的角色上下文构建器。
- Markdown 长期事实与独立 `RoleStateStore`。
- 单一 `AgentTaskManager` / `AgentRuntimeService`，执行与结果表达状态分离。
- `message_id` / `turn_id` / `task_id` 三类关联键。
- 配置与服务图事务式切换。
- Qt 主线程事件桥、后台 CLI/设备/记忆读取。
- 显式不可用聊天 provider，不静默回退 Echo。

## 每次变更的最低验收

```powershell
.\.venv-lite\Scripts\python.exe -m compileall -q lumina_lite
powershell -ExecutionPolicy Bypass -File scripts\test_lite.ps1
```

涉及窗口或资源路径时，再运行：

```powershell
.\.venv-lite\Scripts\python.exe -m lumina_lite.smoke
```

除非用户明确要求，不运行打包。

## 后续实现顺序

1. 先保持边界：任何功能先确认进入现有 runtime、role、memory 或 agent 服务，不新建平行入口。
2. 再补行为：用回归测试覆盖真实故障，包括消息交错、取消、配置切换、provider 不可用和任务结果表达失败。
3. 再处理性能：仅优化已测得的阻塞或重复 I/O，保留 Markdown 真源与可重建缓存。
4. 最后更新文档和诊断字段，确保当前文档不再引用已归档类型。

项目迭代检查是脚本侧工具：`scripts/run_lite_iteration_checks.py` 直接创建 `ProjectIterationService`。它不属于 CompanionRuntime，也不会作为聊天或任务入口。
