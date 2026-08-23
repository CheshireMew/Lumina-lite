# Role Harness 架构

本文档是 Lumina Lite 可见回复链路的设计真源。`CompanionRuntime` 是聊天、记忆操作和 Agent 任务的唯一入口；每次可见回复只调用一次 `RoleHarness.respond()`。

## 1. 数据边界

- Markdown Memory v3 是长期事实唯一真源。
- `RoleStateStore` 的 `memory/role/state.md` 是成长人格和关系状态唯一真源。
- Lumina CLI 任务以其后台服务的 SQLite 事件记录为唯一真源，Lite 的 `LuminaCliTaskManager` 只维护运行中的内存投影；其他外部 CLI 任务由 `AgentTaskStore` 持久化。同一个任务始终只有一个所有者，不会在两套存储中重复维护。
- `avatar_id` 只表示形象。更换形象或显示名称不会更换人格、关系和记忆。
- 执行 CLI 只接收 `TaskBrief`、当前消息和与执行有关的工作区指令或产物偏好。

## 2. 输入优先级

RoleHarness 按固定优先级组装请求：

1. Runtime 事实、权限和格式硬约束；
2. 用户填写的系统提示词；
3. 用户手动确认的人格滑杆和人格倾向；
4. 后台整理出的自动人格倾向；
5. 当前关系状态和短期情绪。

`identity` 明确包含 `companion_name` 和 `user_name`。人格轴包括主见、温暖、玩笑、坦率和主动；新状态全部为 `0.0`，不预设固定人格。

## 3. ConversationTurnEnvelope v2

模型返回 `route`、`dialogue_act`、`user_need`、`response_mode`、`speech`、`affect`、`grounding`、可选 `task`、`task_control` 和 `memory_intent`。

`user_need` 描述用户当下需要连接、信息、倾听、安慰、庆祝、讨论、意见、行动还是修复；`response_mode` 决定参与、回答、倾听、安慰、庆祝、探索、挑战、澄清或确认。`speech` 是唯一展示和朗读的角色语言，动作只由 `affect` 驱动。

显式记忆请求也通过同一个 Envelope：模型只能对本轮提供的真实 `memory_id` 做更新、归档或确认；创建和修改必须引用 `current_message`。历史写入成功后才执行 Markdown 操作，操作成功后才发布角色回复，失败时发布确定性失败提示。

## 4. 事实门禁

`grounding.claims` 的每条声明都有 `kind`：

- `memory` 只能引用活动 Markdown 记忆 ID；
- `conversation` 只能引用当前消息或最近真实对话；
- `runtime` 只能引用任务、工作区、权限和执行结果。

回忆缺少来源时必须列出不确定事项。任务结果必须引用 Runtime facts；完成状态、文件变化和产物路径最终以任务卡中的结构化结果为准。Lumina 不验证模型自带的通用知识，也不建设网络搜索。

## 5. 成长人格

RoleHarness 不在单轮回复中学习人格。唯一的 `ConversationCurator` 每二十个完成回合批量整理长期记忆和人格，启动时会处理不足二十条的遗留批次。

显式反馈至少需要一个用户回合；隐式反馈至少需要三个不同、方向一致的用户回合。任务承接、授权提示、取消、任务结果以及任务成功本身不构成人格证据。单批人格轴最大移动 `0.05`，关系轴最大移动 `0.02`。人工倾向永不被后台修改；用户编辑自动倾向后会转成人工倾向。所有变化写入 `state-audit.jsonl`。

## 6. 可见回复和任务隔离

- 普通聊天、回忆、澄清、任务承接和任务控制各使用一次 `conversation_turn` 请求。
- CLI 完成后的自然结果概括使用一次 `runtime_event_turn` 请求。
- slash 命令是 Runtime 的系统通知，不伪装成角色台词，不进入 TTS 或人格学习。
- `ConversationCurator` 是后台批处理，不属于可见回复调用次数。

实现位于 `lumina_lite/companion/role/`、`lumina_lite/memory/conversation_curator.py`、`lumina_lite/companion/lumina_cli_task_manager.py` 和 `lumina_lite/companion/agent_task_store.py`。
