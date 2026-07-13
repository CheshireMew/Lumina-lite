# Lumina Lite 伴侣化实现路线图

本文档把 [companion-product-principles.md](companion-product-principles.md) 和 [companion-experience-architecture.md](companion-experience-architecture.md) 拆成可执行的工程路线。它不是新的产品方向，也不是 Hermes 迁移清单；它只回答一个问题：

```text
如何把 Lumina Lite 从“能聊天、能做事”
继续推进成“有记忆、有温度、能长期陪伴用户的 AI 虚拟伴侣”。
```

优先级顺序：

```text
关系连续性
  -> 当前气氛判断
  -> 角色一致表达
  -> 可见、可修正的记忆
  -> 明确授权后的本地行动
  -> 更多工具和自动化
```

只要某个功能会让夜希更像命令行 Agent、更不像长期伴侣，就必须回到这个顺序重新判断。

## 1. 当前基座

当前代码已经具备这些基础边界：

- `CompanionRuntime` 是文本、语音转写、Agent 任务和项目迭代检查的统一入口。
- `CompanionTurnAssessment` 已经承接每轮对话的 intent、emotion、intimacy、memory_action、avatar_cue、response_style。
- `MemoryService` 和 `MarkdownMemoryStore` 已经把长期记忆收束到 Markdown。
- `MemoryContextPack` 已经把派生用户画像、派生角色画像、关系状态、相关事件和最近事件分开。
- `ContextPack` 只把派生用户画像、派生角色画像、关系状态、相关事件、当前判断和能力边界交给 LLM provider；原子事实、偏好和指令不会重复注入。
- 所有用户可见的模型回复统一经过 `VISIBLE_REPLY_PROTOCOL` 和 `normalize_visible_reply()`；陪伴聊天、任务模式 `assistant_reply`、任务确认与结果转述共享同一边界，舞台动作不会进入显示、历史或角色特质证据。
- `CompanionResponse` 已经携带 text、emotion、avatar_motion、tts_style、memory_updates、task_state。
- Agent 模式已经有唯一 `AgentTaskManager`、`AgentRuntimeService`、授权 workspace 和普通聊天/任务执行的路由边界。
- Agent 任务结果已经能沉淀为“完成了什么、遇到什么、下一步是什么”的共同任务 episode。
- relationship prompt 摘要已经能区分关系事实、用户偏好、相处约定和共同目标，完整 Markdown 仍作为可追溯真源保留。
- UI 已经有记忆面板、设置页、聊天控制台、角色窗口、TTS/STT 可选 provider。

这些是后续路线的单一真实边界。新增能力必须进入这些边界，不新增第二套聊天入口、记忆入口或任务入口。

## 2. 目标体验

目标不是让用户觉得“这个工具功能很多”，而是让用户在长期使用中形成下面的感受：

- 她记得我是谁、我在做什么、我们怎么相处。
- 她能分辨我是在闲聊、低落、焦虑、规划，还是明确要她做事。
- 她说话像同一个人，不会一会儿像客服，一会儿像命令行日志。
- 她不会擅自执行本地操作，也不会在我需要行动时只会安慰。
- 她做完事后能用自然语言汇报，并把稳定结果沉淀成记忆。

工程上，这意味着每轮对话都要经过同一条链：

```text
User input
  -> CompanionRuntime
  -> CompanionTurnAssessment
  -> MemoryContextPack
  -> ContextPack
  -> chat reply OR authorized AgentTaskManager
  -> CompanionResponse
  -> RuntimeEvent
  -> UI / Avatar / TTS / Memory
```

## 3. 阶段一：身份和边界锁定

目标：让夜希的身份、默认能力边界和配置入口稳定下来。

已经具备：

- 默认 system prompt 已经收口为“夜希，一个本地优先、长期陪伴用户的 AI 虚拟伴侣”。
- 普通聊天默认不声称已经执行本地操作。
- 只有明确开启 Agent 模式并授权工作区后，才汇报实际执行结果。
- 旧默认提示词可以迁移到新夜希提示词，但用户自定义提示词不被覆盖。
- 设置页已经用短说明区分聊天模式、Agent 模式、授权文件夹和本地 Markdown 记忆边界。
- 首次空档案启动时，控制台会提示：长期记忆保存在本地 Markdown，可在记忆面板查看、修正、停用；默认聊天不会读写本地文件，只有 Agent 模式和授权文件夹明确成立后才执行本地任务。
- 配置文件缺失、TOML 损坏或关键 section 类型错误时，`load_config()` 会回到夜希伴侣默认值；旧 Lumina Lite 默认提示词只迁移为夜希默认提示词，自定义人格不被覆盖。
- 配置损坏或关键 section 异常被恢复时，runtime 会发布 `config_recovery_notice`，控制台会用非阻塞系统提示说明原因、配置路径和当前已使用夜希默认配置。
- 设置页会在配置恢复后显示“配置恢复”提示，说明原因、配置文件路径和异常 section，并提供“打开配置位置”按钮。
- 设置页保存成功后会通过 `config_saved` patch 清除 runtime 的旧恢复状态，并隐藏当前设置页提示，避免用户修复配置后继续看到旧告警。

继续补强：

- 配置恢复提示后续可以增加“查看默认配置差异”，帮助用户判断哪些字段已被重置。

验收标准：

- 新安装默认身份是夜希，不是泛化助手。
- 本地旧默认配置不会把运行时拖回旧身份。
- 自定义人格不会被自动迁移覆盖。
- README、示例配置、默认配置、provider fallback 里的默认身份一致。

## 4. 阶段二：每轮伴侣判断

目标：每轮对话先判断“这句话在关系里是什么意思”，再决定回复、记忆和动作。

当前结构：

```text
CompanionTurnAssessment
  intent
  emotion
  intimacy
  memory_action
  avatar_cue
  response_style
```

下一步要增强的不是字段数量，而是判断质量和可验证性。

已经具备：

- 情绪判断已收成有序 `EMOTION_CATEGORIES` 分类表，每类集中维护关键词、默认 intent、亲近度、动作和回复风格；测试矩阵覆盖 low、frustrated、happy、planning 的边界和优先级。
- intent 判断已通过 `CompanionTurnSignals` 收口，集中表达 planning、直接回答、本地任务等信号；测试矩阵覆盖 `chat`、`planning`、`emotional_support`、`agent_request`、Agent 开关、情绪和任务重叠、以及“别安慰我，直接做”的优先级。
- `CompanionTurnAssessment.response_strategy` 已经把回复策略拆成优先级、开场方式、展开节奏和避免事项，并进入 prompt 与 runtime event；低落、直接推进、普通聊天、规划和 Agent 请求会得到不同策略。
- `companion_turn_assessed` runtime event 会携带 assessment 和 signals，方便 UI 或调试面板观察判断来源；signals 不进入 `to_prompt_section()`，避免内部字段污染模型回复。
- 桌面状态胶囊会在回合结束后显示关系模式、意图和策略短标签，例如“长期伙伴·安抚·先安抚”，让用户能看到夜希这轮是按什么方式回应的。
- 桌面工具栏已有“本轮状态”入口，会展示最近 8 轮 assessment、response strategy、signals、每个 context_pack 阶段的分区长度/短预览和 Agent 决策，方便确认模型实际收到了哪些上下文，以及 Agent 为什么执行、跳过或回退。

需要补强：

- assessment 调试还需要升级成可筛选、可对比的完整面板；当前先展示最近 8 轮状态，不把内部字段塞进聊天正文。

验收场景：

```text
用户：我今天有点累，脑子转不动。
期望：
  intent = emotional_support
  emotion = tired 或 low
  intimacy = needs_comfort
  avatar_cue = concerned 或 soft_nod
  tts_style = soft
  回复先接住状态，不马上抛任务清单。
```

```text
用户：这个项目具体下一步怎么做？
期望：
  intent = planning
  emotion = focused 或 calm
  response_style = practical
  回复给路线、取舍和下一步，不泛泛鼓励。
```

```text
用户：开启 Agent 后帮我改授权目录里的 README。
期望：
  intent = agent_request
  普通聊天模式下不执行。
  Agent 模式且 workspace 有效时才进入 AgentTaskManager，并由唯一 AgentRuntimeService 执行。
```

## 5. 阶段三：关系记忆生命周期

目标：记忆不是“存更多文本”，而是让关系可持续。

长期记忆分层：

```text
items/profile/
  用户稳定画像。

items/relationship/
  用户和夜希之间的相处方式、共同目标、长期约定。

items/preference/
  回答风格、语言、节奏、禁忌、工具偏好。

items/instruction/
  用户明确要求长期遵守的规则。

items/episode/ 与 items/task/
  阶段性事件、完成过的重要任务、关系节点。

history/*.jsonl
  原始对话流水，按日期只追加，不直接等同长期记忆。
```

已经具备：

- 项目北极星“有记忆、有温度的 AI 虚拟伴侣”会进入 relationship，而不是 profile。
- 用户偏好和关系定位会通过 `MemoryService` 捕获。
- Agent 任务结果可以写入 episodes。
- UI 会显示记忆捕获状态。
- 每条长期记忆独占一个 Markdown 文件；首行 JSON 元数据保留 source、confidence、status 和 created_at。
- 冲突或重要关系变化会先进入 pending，不直接覆盖 prompt；pending relationship 会带确认原因、当前已启用关系、待确认候选和可读候选对比。
- 用户可以在记忆面板或聊天里确认、停用、批量确认、批量停用待确认记忆。
- relationship 已有 prompt 摘要，避免完整 Markdown 元数据和过长历史直接进入 prompt。
- episode/task 条目已经带 `episode_type` 元数据，区分 `task_result`、`common_experience`、`phase_milestone`；记忆面板详情显示可读事件类型，prompt 和快照可读文本会过滤这类元数据。
- `MemoryContextPack.relationship_card` 已经把长期关系状态整理成关系卡片，包含关系角色、关系阶段、共同重点和相处约定；UI/snapshot 会展示它，prompt 的关系上下文也会先使用这张卡片，再附上压缩后的 `relationship_summary` 作为关系细节。

需要补强：

- 用户说“这条记忆不对”时，当前已支持修改或废弃对应条目；后续还可以继续增强逐词级 diff，但当前/候选关系已经分区展示。

验收场景：

```text
用户：以后你和我讨论这个项目时，直接一点，但不要变成冷冰冰的工具。
期望：
  items/preference/ 记录“直接一点”。
  items/relationship/ 记录“不要变成冷冰冰的工具”这类相处约定。
  后续回复能体现这个偏好。
```

```text
用户：刚才那条记忆不对，我不是想做通用 Agent，我想做虚拟伴侣。
期望：
  新旧记忆有可追踪来源。
  旧条目不再作为当前关系状态注入。
  items/relationship/ 保留修正后的产品方向。
```

## 6. 阶段四：Prompt 和回复契约

目标：让模型每轮都知道“我是谁、用户是谁、我们在哪里、这轮该怎么回应、我能不能做本地操作”。

目标 prompt 分区：

```text
角色身份
关系状态
用户画像
用户偏好
长期指令
相关事件
最近对话
当前回合判断
能力边界
```

已经具备：

- `OpenAICompatibleLLMProvider` 会注入结构化记忆和能力边界。
- `EchoLLMProvider` 会用关系和偏好上下文做测试回显。
- `ContextPack` 已经是 provider 的统一输入。

需要补强：

- 不同 provider 必须使用同一份 `ContextPack`，不能各自拼私有上下文。
- prompt 中的内部字段不能泄漏到最终回复。
- Agent planner prompt 和普通聊天 prompt 要共享关系记忆，但工具说明不能污染普通聊天。
- 长工具输出必须先摘要，再进入回复和记忆。

验收标准：

- 普通聊天不会输出内部 assessment 字段。
- 模型知道默认不能执行本地操作。
- 用户偏好能稳定改变回复风格。
- Agent 结果汇报仍然像夜希说话，不变成 CI 日志。

## 7. 阶段五：角色表现和语音温度

目标：角色动作、语音风格和窗口反馈不是装饰，而是当前气氛的外显。

当前链路：

```text
CompanionTurnAssessment.avatar_cue
  -> CompanionResponse.avatar_motion
  -> RuntimeEvent
  -> AvatarDirector / AvatarWindow

CompanionTurnAssessment
  -> tts_style
  -> TTS provider
```

已经具备：

- `AvatarDirector` 已建立 avatar cue 到 manifest motion 的稳定候选映射，例如 concerned -> sad/sleepy/thinking/idle，smile -> happy/idle。
- 低刺激 cue 已有独立映射，例如 quiet、needs_space、tired 会优先选择 sleepy 或 idle，避免用户需要空间时仍播放兴奋动作。
- `avatar_motion_requested` 事件会携带 requested motion、最终 motion、候选链和 fallback 标记，方便 UI 与调试判断动作为什么这样回落。
- 缺少某个动作时会 graceful fallback，而不是无响应。
- TTS style 已覆盖 natural、soft、clear、bright、quiet 等稳定风格，SAPI 和 Edge TTS 会按 style 调整语速或音高。
- 长回复语音会先按段落和自然句末分块，再逐段交给 TTS provider；`tts_started` 事件会携带 chunk index/count，避免一口气读超长文本。

需要补强：

- 继续补齐不同角色 manifest 的动作资源，让每个 cue 都有更合适的一阶动作。
- 长回复分块还可以继续根据语义重心和用户中断习惯调停顿，而不是只按长度和标点。
- 用户低落或疲惫时，动画和语音的低刺激策略还可以继续细化到更短默认回复。

验收场景：

```text
用户：我有点撑不住。
期望：
  动作不是 excited。
  语音不是 clear/bright。
  文本先短句承接，再给小下一步。
```

```text
用户：太好了，终于跑通了！
期望：
  emotion = happy
  avatar_cue = smile 或 excited
  语音可以更明亮。
```

## 8. 阶段六：Agent 能力伴侣化

目标：Agent 能力不是第二个产品中心，而是夜希在明确授权后帮用户做事的能力。

当前边界：

- 默认 `mode = "chat"`。
- `mode = "chat"` 与 `mode = "agent"` 都只生成一次结构化 `ConversationTurnEnvelope`；chat 模式只允许 `conversation` route，agent 模式额外允许 `clarify`、`task`、`task_control`。
- `ConversationTurnEnvelope` 同时携带场景、意图、回复策略、来源声明、自然台词和可选的 `TaskBrief` / `TaskControl`；任务控制覆盖状态查询、取消、排队追加和授权回答。
- 首次任务回复后立即释放聊天回合；`AgentTaskManager` 是后台任务状态和队列的唯一真源，CLI 执行期间用户仍可聊天，完成结果以带 `task_id` 的异步角色消息返回。
- Agent 必须有授权 workspace。
- 写文件和命令执行必须限制在授权 workspace 内。
- `ConversationTurnEnvelope` 无法解析时使用最小聊天回退，不猜测并启动 CLI。
- 失败已经有统一分类标签，聊天回复和任务 episode 都使用同一套用户可读分类；debug 区仍保留原始 `failure_type` 方便定位。
- AgentRuntimeService 会发布带 task_id 的执行事件；AgentTaskManager 只消费同一 task_id 的状态，避免并发任务串线。
- 每个工具步骤都有同一来源生成的用户可读摘要，并进入 task plan、step started/finished 事件和任务 episode 的关键步骤。
- 桌面聊天面板只展示角色的首次任务回复和最终结果回复；Agent plan、step 和决策详情保留在状态区与调试面板，不再插入系统聊天气泡。
- 命令失败会进一步区分 `test_failed` 和 `dependency_missing`；结构化回合解析失败会在 `agent_decision_made` 中标为 `turn_envelope_validation_failed`，但不会启动 CLI。
- 命令失败分类已继续细化 `packaging_failed`、`config_missing`、`provider_unavailable`，聊天回复和任务 episode 会给出同一套用户可读标签与下一步建议，debug 区保留原始 `failure_type`。
- 任务结果会写入 episodes，并先形成共同任务摘要，避免把大日志直接当长期记忆。

需要补强：

- 后续可以把 `context_pack_built`、`agent_decision_made`、assessment 做成完整可浏览调试面板，而不是只在聊天面板展示关键边界提示。

验收场景：

```text
普通聊天模式：
用户：帮我改 README。
期望：
  不执行文件修改。
  说明需要开启 Agent 模式并授权工作区。
```

```text
Agent 模式，workspace = D:\Code\Lumina-lite\data\agent-workspace：
用户：在这个工作区里新建 notes.md，写三条计划。
期望：
  文件只写入授权 workspace。
  回复说明做了什么。
  memory episodes 记录稳定任务结果。
```

```text
Agent 模式：
用户：你觉得我今天这个想法怎么样？
期望：
  直接陪伴式回复。
  不进入工具执行。
```

## 9. 阶段七：可见、可修正、可信任

目标：用户不仅被记住，还能知道“她记住了什么”，并能修正。

已经具备：

- 记忆面板会按派生用户画像、派生角色画像、relationship summary、relationship、recent episodes、episodes 分区展示可读摘要，并去掉 Markdown 元数据噪音。
- 捕获新记忆时，主界面给出轻量反馈。
- 用户可以编辑、停用、确认某条长期记忆。
- 记忆列表会显示状态和来源；默认显示 active/pending，用户打开“显示已停用”后可以查看 archived 条目，确认它们已不进入 prompt。
- 记忆列表可以按用户事实、角色特质、relationship、preference、instruction、episode 筛选；自动角色特质只由至少两个不同回合的角色消息证明，不以用户认可或反对作为审批条件。
- 重要关系记忆变更会进入 pending，可在记忆面板或聊天里确认/停用。
- runtime 会发布 `context_pack_built` 调试事件，包含本轮 assessment、chat/execution_cli 阶段、各上下文分区长度、存在状态和短预览，方便确认真正交给 provider 或 CLI 的上下文。
- 桌面“本轮状态”入口会把最近 8 轮 assessment、同一回合内多个 `context_pack_built` 阶段和 `agent_decision_made` 摘要格式化给用户查看，不需要只靠事件订阅或测试断言。
- runtime 会发布 `agent_decision_made` 调试事件，记录聊天模型给出的 `chat`、`clarify`、`task`、`task_control` 路由、解析状态、goal 和相关上下文数量，方便排查任务模式路由。

需要补强：

- 长期关系状态确认已经能在记忆详情中分区展示当前已启用关系和待确认候选；后续可升级为逐词级 diff。
- 可以把 `context_pack_built`、`agent_decision_made` 和 assessment 进一步做成可筛选、可对比的调试面板。

验收标准：

- 用户能在 UI 中找到“关系状态”。
- 用户能停用错误记忆，并能显式查看已停用条目。
- 删除后下一轮 prompt 不再注入该条记忆。
- 记忆面板不展示 Markdown 元数据噪音。

## 10. 阶段八：长期关系增强

目标：让夜希能跨天、跨任务保持连续性。

已经具备：

- Agent 任务 episode 会记录共同任务摘要：完成了什么、结果状态、关键步骤、遇到什么、下一步。
- relationship 已形成 prompt 短摘要，避免把完整 Markdown 元数据和过长历史直接塞入模型上下文。
- relationship prompt 摘要会区分“关系事实”“用户偏好”“相处约定”“共同目标”。
- 记忆面板和 `memory_snapshot()` 已能单独展示 relationship prompt 摘要，方便用户理解夜希实际如何概括关系状态。
- recent_turns 只负责短期上下文，不承担长期事实。
- 新 runtime session 的首轮如果有 recent episode，会把它标记为“会话接续”线索，允许自然引用最近记录，但禁止假装一直在场。
- `MemoryContextPack.session_resume_hint()` 会从 recent episodes 里提炼无 metadata 的短接续线索；runtime 会在首轮发布 `session_resume_hint_built`，`memory_snapshot()` 和记忆面板也会展示这条线索。
- 已有 relationship 上下文时，重要关系变更会先写成 pending 记忆，不进入 prompt；用户在记忆面板或聊天里确认后才变为 active，也可以在聊天里按序号确认或撤销。
- 记忆面板会给 pending 条目标出“待确认 1/2/3”，让聊天里的“第一条/第二条”可以和 UI 对上。
- 待确认关系记忆会说明“这看起来会调整已有关系记忆”，并展示当前已启用关系与待确认候选，帮助用户判断确认还是停用。
- pending 记忆支持批量确认或批量停用，记忆面板和聊天都可以触发。
- `record_task_result()` 已能把连续 3 条 active task 记忆合并成一条 `task_phase_summary` episode，并归档原始 task 条目；prompt 保留阶段共同经历，Markdown 仍保留原任务来源。

继续补强：

- episodes 定期摘要还需要从固定 3 条任务阈值升级为按项目阶段、时间跨度或用户确认的更细策略。
- 重新打开应用时的首轮文案还可以继续打磨，例如何时主动说“我看到最近记录里我们做到……”，以及何时完全不提旧记录。
- 长期关系状态确认后续可继续升级为逐词级 UI diff。

验收场景：

```text
前一天：
用户和夜希确定 Lumina 的目标是有记忆、有温度的虚拟伴侣。

第二天：
用户：我们昨天定的方向是什么？

期望：
  夜希能引用 relationship/episode 中的方向。
  不需要原始对话全量在上下文里。
```

## 11. 测试策略

每次推进都至少覆盖三类测试：

```text
结构测试
  配置、数据类、ContextPack、MemoryContextPack、CompanionResponse。

行为测试
  用户话术 -> assessment -> prompt/context -> response event。

边界测试
  Agent 模式关闭、workspace 越界、旧默认迁移、自定义配置保留。
```

建议维护一组固定伴侣场景：

- 疲惫求安慰。
- 焦虑但需要下一步。
- 开心分享进展。
- 明确设定长期偏好。
- 修正错误记忆。
- 普通聊天模式下请求改文件。
- Agent 模式下请求授权目录内操作。
- Agent 模式下普通闲聊。
- 任务失败后的温和汇报。

验收命令至少包括：

```powershell
python -m compileall -q lumina_lite
python -m pytest tests/test_lumina_lite_runtime.py -q
```

涉及窗口、打包或资源路径时，再跑：

```powershell
$env:QT_QPA_PLATFORM="offscreen"
$env:LUMINA_LITE_SMOKE_MS="300"
.\.venv-lite\Scripts\python.exe -m lumina_lite.main
npm run build
```

## 12. 下一批实现顺序

优先按下面顺序推进，避免先堆复杂 Agent 工具：

1. 记忆修正能力：让用户能废弃或编辑错误长期记忆。
2. assessment 测试矩阵：把情绪、规划、Agent 请求、普通聊天的边界测清楚。
3. relationship 摘要：为长期关系状态生成短摘要，减少 prompt 噪音。
4. avatar 资源覆盖和动作时长：让已建立的 cue 映射在更多角色 manifest 上有高质量动作资源。
5. Agent 失败分类细化：把测试失败、解析失败和依赖缺失进一步拆成更具体的伴侣式汇报。
6. 记忆面板交互增强：展示来源、状态和可修正入口。
7. 阶段记忆策略增强：把固定阈值的任务合并升级为按项目阶段、时间跨度和用户确认共同决定的阶段经历。

每一项都必须满足：

- 进入 `CompanionRuntime` 或它下游的既有服务边界。
- 不恢复旧 Electron / React / FastAPI / PostgreSQL / Live2D 主线。
- 不引入 Vision、embedding 或向量库作为主线。
- 不新增绕过 `MemoryService` 的记忆写入口。
- 不新增绕过 Agent workspace 的本地操作入口。

## 13. 决策规则

遇到新功能时，按下面问题判断：

```text
1. 它会让用户更相信夜希是长期伴侣吗？
2. 它是否需要长期记忆，还是只是一次性任务？
3. 它是否必须执行本地操作？
4. 如果需要执行，本地操作是否在授权 workspace 内？
5. 它的结果是否应该写入 relationship、preference、instruction 或 episode？
6. 它是否会让普通聊天 prompt 被工具说明污染？
7. 它是否会产生第二套入口或第二套状态？
```

如果第 7 个问题答案是“会”，默认拒绝或重构后再做。

## 14. 最终形态

理想状态下，Lumina Lite 的强大不是通过“工具列表很长”体现，而是通过稳定闭环体现：

```text
她知道自己是谁。
她知道用户是谁。
她知道我们之间的关系。
她知道当前气氛。
她知道什么时候该陪伴，什么时候该行动。
她行动时有边界。
她做完后能沉淀记忆。
她下次还能接上。
```

这就是 Lumina Lite 区别于通用 Agent 平台的核心。
