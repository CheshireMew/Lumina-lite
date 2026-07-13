# Role Harness 架构

本文档是 Lumina Lite 角色生成链路的唯一设计真源。每个用户可见的角色回复由一次结构化模型调用完成；路由、场景理解、来源声明、任务意图与最终台词属于同一个回合结果。

## 1. 唯一边界

- `CompanionRuntime` 是聊天、任务和任务控制的唯一入口。
- `RoleHarness.respond()` 是普通回合里唯一调用聊天模型的边界，同时产生回合判断和用户可见语言。
- `MemoryService` 与 Markdown 文件是长期事实的唯一真源。
- `RoleStateStore` 的 `memory/role/state.md` 是角色特质与关系数值的唯一真源。
- 执行 CLI 只接收 `TaskBrief`；场景、人物身份、角色状态、关系状态、回复策略与角色提示词都留在聊天侧。

```mermaid
flowchart LR
    U["用户消息"] --> H["RoleHarness.respond 一次调用"]
    M["Markdown 事实"] --> H
    C["最近原始对话"] --> H
    S["RoleStateStore"] --> H
    R["Runtime 实时状态"] --> H
    H --> E["ConversationTurnEnvelope"]
    E --> G["确定性 schema / 来源 / 形式门禁"]
    G --> V["原子发布 + TTS"]
    G --> S
    E -->|"route = task"| B["TaskBrief"]
    B --> CLI["执行 CLI"]
    CLI --> F["Runtime facts"]
    F --> H2["异步结果的一次结构化调用"]
    H2 --> V2["结果发布 + TTS"]
```

## 2. 一次调用的输入

模型接收以下结构化数据：

1. `identity`：显示名称和用户主动填写的身份备注，默认不预设性格。
2. `character_state`：主见、亲近表达、玩笑倾向、直接程度、主动程度。
3. `relationship_state`：熟悉度、信任、摩擦。
4. `sources.current_message`：当前用户消息，固定 ID 为 `current_message`。
5. `sources.recent_turns`：带 turn/role ID 的最近原始对话。
6. `sources.memory`：带稳定 ID 的 Markdown 长期事实。
7. `sources.runtime_facts`：带稳定 ID 的任务、工作区与运行状态。
8. `contract`：当前允许的 route、字段 schema，以及异步事件的强制 dialogue act。

提示内核只描述正向生成目标：明确局面、理解意图、选择回应策略、声明事实来源、生成直接语言。它不依赖失败样例、风格黑名单或逐项补丁。

## 3. ConversationTurnEnvelope

模型一次返回：

- `route`：`conversation | clarify | task | task_control | runtime_event`。
- `dialogue_act`：一般回应、回忆、修正、澄清、任务承接、任务控制、权限或任务结果。
- `scene`：一句话概括本轮真实局面。
- `user_intent`：一句话概括用户真正想表达或完成的事。
- `response_strategy`：一句话概括本轮回应要达到的效果，不展开成长篇思维链。
- `speech`：唯一展示和朗读的人物语言。
- `affect`、`stance`、`relationship_observation`：动作提示和缓慢成长观测。
- `grounding.claims`：台词里的来源性事实及其 `source_refs`。
- `grounding.uncertain_points`：当前来源无法确认的事项。
- `task` / `task_control`：仅对应 route 使用的结构化执行数据。

`respond`、`recall`、`repair` 都是同一次 conversation 回合里的对话动作，不再对应独立路由请求或独立渲染请求。Agent 模式也不再先调用一个任务判断模型；任务路由和自然承接台词由同一个 Envelope 返回。

## 4. 事实边界

- 当前消息、最近对话、长期记忆和 Runtime facts 都有独立 ID 空间。
- `grounding.claims` 中每条事实必须引用本轮实际提供的 source ID。
- 未知 ID、空来源事实或来源越界会让整条候选失效。
- 回忆动作必须具备记忆/最近对话来源，或者明确填写 `uncertain_points` 并以不确定方式回答。
- 权限与任务结果必须引用 Runtime source。
- 助手历史维持语言连续性，但不会自动晋升为 Markdown 长期事实。

这样，无来源的“我当然记得”无法靠一个合法记忆 ID 掩盖额外捏造；模型需要逐项声明它实际借用了什么来源。

## 5. 角色成长

- `respond`、`recall`、`repair` 可以缓慢更新角色特质和关系状态。
- `task_result` 只更新关系状态。
- 澄清、任务承接、权限和任务控制不参与性格学习。
- 单次角色特质变化最多 `0.05`，单次关系变化最多 `0.02`。
- 每次更新写入 `state-audit.jsonl`，保留更新前、观测值、学习范围和更新后状态。

## 6. 确定性门禁

模型返回后只运行本地确定性检查，不再调用第二个 LLM 审核：

1. 解析完整 JSON 与必填分析字段。
2. 校验 route 与 dialogue act 的合法组合。
3. 校验 Agent 模式、强制 Runtime event 和任务结构。
4. 校验每条 claim 的来源 ID，并按来源类型归档引用。
5. 校验回忆的不确定性和 Runtime event 的事实来源。
6. 拦截括号舞台块以及明显的第三人称动作叙述。
7. 任一检查失败时丢弃整个候选，使用最小可靠回退。

门禁不改写台词。用户看到的始终是完整通过的原子回复。

## 7. 调用次数与任务隔离

- 陪伴模式普通聊天、回忆和修正：一次聊天模型调用。
- Agent 模式普通聊天、澄清、任务承接和任务控制：一次聊天模型调用。
- CLI 完成后的任务结果：该异步可见结果使用一次聊天模型调用。
- Memory Curator 是独立的后台记忆批处理，不属于可见回复生成链路。
- CLI 输入由 Envelope 中的 `TaskBrief` 单独提取，角色分析字段不会进入执行提示。

回归测试必须直接记录 `request_purpose`，证明一个可见回合只有一个 `conversation_turn` 或 `runtime_event_turn` 请求，并验证 CLI 请求中不存在角色身份、关系、特质、scene 或 response strategy。

实现与测试入口分别位于 `lumina_lite/companion/role/` 和 `tests/runtime_test_role_harness.py`。
