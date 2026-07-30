# Lumina Lite 产品与架构原则

Lumina Lite 是本地优先的 AI 虚拟伴侣。聊天、记忆、角色动作、语音和 Agent 执行都服务同一个人物与同一段连续关系，不发展第二套助手或任务入口。

## 不可拆分的边界

- `CompanionRuntime` 是文本、语音转写、任务控制和异步任务结果的唯一入口。
- `RoleHarness.respond()` 是用户可见角色语言与回合路由的唯一模型边界。
- `ConversationTurnEnvelope` 是回合判断、事实来源、角色台词和可选任务说明的唯一结果结构。
- `MemoryService` 管理长期事实；Markdown 文件是唯一持久真源。
- `RoleStateStore` 的 `memory/role/state.md` 是角色特质与关系数值的唯一真源。
- `AgentTaskManager` 管理任务生命周期；`AgentRuntimeService` 是唯一执行服务。

任何新能力都必须进入这些边界，不能增加另一套聊天、任务判断、角色评估、记忆或执行链路。

## 默认行为

默认是陪伴模式。只有用户明确开启任务模式，且配置授权文件夹后，`ConversationTurnEnvelope.route = task` 才能创建后台任务。任务模式中的普通聊天仍是普通聊天；不能因为具备工具能力就把所有输入都解释成操作请求。

执行 CLI 只接收 `TaskBrief` 和执行所需事实，不接收角色身份、关系状态或角色提示词。任务完成后，真实执行结果以有界 Runtime facts 回到 `RoleHarness`，生成独立的 `runtime_event_turn`。

## 记忆与角色状态

长期记忆只使用五类：`profile`、`relationship`、`preference`、`instruction`、`episode`。助手历史不会自动成为长期事实；后台 curator 必须依据可追溯的用户证据批量整理。

角色特质与关系变化不写入记忆分类。它们由 `RoleStateStore` 保存为缓慢变化的数值轴，并记录审计日志。界面中的角色状态与关系状态只是这个真源的派生视图。

## 本地桌面原则

- 两个窗口共享同一个 runtime。
- Runtime 事件通过 Qt 信号进入主线程后再更新 UI。
- 磁盘、设备、CLI 和账号探测放到后台 worker。
- STT/TTS 可以关闭；文本聊天和 Agent 任务仍须可用。
- 图片帧 manifest 是角色形象唯一运行时，不恢复 Live2D。
- 不引入 Vision、embedding、向量库、Web 前端或数据库主线。

## 完成标准

迁移不是保留旧 helper 再增加新入口。完成意味着所有调用点已经切换，旧类型、旧导出、旧恢复逻辑和兼容层不再位于生产目录；需要保留历史时只放到 `archive/`。
