# CompanionRuntime 当前边界

旧 Electron/FastAPI/PostgreSQL/Live2D 迁移说明与早期对话服务方案已归档到 `archive/legacy_architecture_docs/companion-runtime-refactor.md`。本文只描述当前运行时的职责。

## CompanionRuntime 负责

- 接收文本、语音转写和任务控制输入。
- 保证同一时间只有一个前台聊天回合。
- 作为唯一应用门面，把前台回合、后台任务、语音、记忆和配置操作交给各自的职责对象。
- 以事务边界切换配置和不可变服务图。

## CompanionRuntime 不负责

- 不实现第二套聊天或任务入口。
- 不保存另一份角色评估状态。
- 不直接实现项目迭代检查。
- 不承担 QML 消息列表、CLI 探测缓存或界面格式化。
- 不把执行 CLI 的原始输出当成长期记忆。

主要组合对象：

```text
CompanionRuntime
  ForegroundTurnCoordinator -> RoleHarness
  BackgroundAgentCoordinator -> AgentTaskManager -> AgentRuntimeService
  ConversationPublisher -> TurnRepository
  RuntimeMemoryController -> MemoryService + ConversationCurator
  SpeechRuntime -> optional STT/TTS providers
  RuntimeServiceGraph -> providers, memory, role and Agent services
  AvatarDirector
```

`CompanionRuntime` 不再包含前台回合分支、后台 Agent worker、消息发布、语音会话或记忆整理的具体实现。所有服务图读写都经过 `_service_graph_lock`。配置更新先构建候选对象并停稳旧服务，再提交配置和替换引用；不能让读取方看到新配置配旧服务或旧配置配新服务的中间状态。
