# Lumina Lite 当前体验架构

本文描述当前实现，不记录旧架构迁移过程。角色生成细节以 [role-harness.md](role-harness.md) 为准，CLI 执行细节以 [agent-cli-architecture.md](agent-cli-architecture.md) 为准。

## 一次普通回合

```text
用户消息
  -> CompanionRuntime
  -> MemoryService 提供 Markdown 长期记忆与 JSONL 最近对话
  -> RoleHarness 构建有 token 预算、带 source_id 的 ContextPack
  -> 聊天 provider 返回 ConversationTurnEnvelope
  -> 本地门禁校验 route、字段、来源与表达形式
  -> 以 message_id + turn_id 发布完整回复、角色状态、动作与 TTS
  -> TurnRepository 写入 JSONL 对话历史
```

`RoleHarness` 同时决定 `route`、`dialogue_act`、场景、意图、回复策略、`speech`、`affect` 和来源声明。生产代码中不存在前置角色判断或第二次角色润色。

## 任务回合

任务模式由用户显式开启。`route = task` 时，Envelope 内的 `TaskBrief` 交给 `AgentTaskManager` 排队，聊天回合在任务承接回复发布后结束。执行由唯一 `AgentRuntimeService` 调用选定 CLI。

任务状态以 `task_id` 关联。执行成功与结果表达是两个状态：结果模型暂时不可用时，真实执行仍保持 `completed`，Runtime 使用确定性文本展示结果并单独记录 presentation error，不能把已完成操作改成执行失败。

## 桌面状态

- `QmlBridge` 只保留 QML 属性和 Slot 门面；设置、连接、记忆、历史、语音、角色展示、运行时事件和后台任务分别由独立 controller/service 持有状态。
- 助手消息使用 `message_id` 精确更新，不按“最后一条助手消息”猜测。
- 当前回合调试状态使用 `turn_id` 过滤；异步任务结果不会覆盖后来聊天回合。
- `ConversationMessageStore` 维护有序消息与关联更新。
- `CliCatalogService` 缓存后台 CLI/账号探测结果。
- `QtEventBridge` 把任意 Runtime 线程的事件排队到 Qt 主线程。
- 历史记录分页加载；Markdown store 在进程内追加时更新缓存，外部变更时按文件时间重新读取。

## 记忆与成长

Markdown 长期记忆分类是 `profile / relationship / preference / instruction / episode`。角色自身特质不属于记忆分类；角色与关系数值保存在 `role/state.md`。Memory 面板分别展示长期事实、角色状态和关系状态，不把派生状态伪装成另一份真源。

## 配置切换

配置和服务图共享同一个锁。变更流程是：准备候选配置和候选服务、确认旧 curator/语音/执行服务停止、提交配置、一次性替换服务图、发布 `config_changed`。候选构建或旧服务停机失败时不提交配置。记忆路径变化后，桌面会使旧刷新失效并重新加载历史和记忆。

## Provider 边界

选择到有效聊天资料时创建对应 provider；资料缺失或不兼容时返回显式不可用 provider 并在请求时报告错误。只有用户明确选择 `builtin:echo` 才使用本地 Echo，不能静默把连接错误伪装成正常回复。
