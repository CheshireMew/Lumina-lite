# Hermes Agent 架构研究与 Lumina Lite 吸收方案

本文档研究 `docs/hermes-agent-main` 的主要架构、功能系统和对 Lumina Lite 的可迁移价值。它不是迁移清单，也不是要把 Hermes 复制进 Lumina。Lumina Lite 的产品北极星仍然是“有记忆、有温度、能长期陪伴用户的 AI 虚拟伴侣”；Hermes 只能作为 Agent 能力、记忆生命周期和工具编排的参考来源。

结论先行：

- Hermes 是一个完整 Agent 产品仓库，不是单独的聊天循环库。
- 它的强项是多入口 Agent runtime、工具执行、技能系统、上下文压缩、长期记忆、跨平台网关和桌面端会话管理。
- Lumina Lite 应吸收的是“单一运行时、上下文生命周期、记忆围栏、工具边界、任务结果沉淀”这些机制。
- Lumina Lite 不应吸收 Hermes 的 Electron 桌面、网页文档站、跨平台消息网关、复杂 skill 生态、云端 terminal backend、外部 memory provider 膨胀路线。
- 对 Lumina 来说，Agent 能力必须低于伴侣关系体验；Hermes 的 Agent loop 应被包进 `CompanionRuntime`，不能成为第二套产品中心。

## 1. Hermes 总体产品结构

`docs/hermes-agent-main` 是一个多端 Agent 产品：

```text
Hermes Agent
  CLI / TUI
  Desktop app
  Messaging gateway
  ACP adapter
  Agent runtime
  Tool registry and execution
  Memory providers
  Skills system
  Pet / character system
  Cron automations
  Website docs
  Installers and packaging
```

主要目录职责：

```text
agent/
  Agent runtime、conversation loop、prompt、memory、tools、compression、
  model adapters、provider registry、pet、skill、TTS/STT、错误恢复。

tools/
  具体工具、tool registry、terminal backend、结果预算、RPC、MCP、
  文件和命令执行能力。

apps/desktop/
  Electron 桌面端，包括会话、聊天 UI、设置、pet overlay、
  gateway、profiles、skills、artifacts 等页面。

gateway/
  Telegram、Discord、Slack、WhatsApp、Signal、Email 等消息平台入口。

acp_adapter/
  Agent Client Protocol 适配层，把 Hermes 暴露给兼容客户端。

skills/
  可被 Agent 加载和调用的过程性能力。

cron/
  定时自动化任务。

website/
  Docusaurus 文档站和技能目录页面。
```

Hermes 的产品目标是“self-improving AI agent”：让 Agent 在任务中学习、生成技能、沉淀记忆、跨会话持续工作。Lumina Lite 的产品目标不同：用户首先看到的是夜希这个长期伴侣，Agent 只是她在明确授权后做事的能力。

## 2. Hermes 核心运行架构

Hermes 的核心循环集中在 `agent/conversation_loop.py`。文件注释说明它从旧 `run_agent.AIAgent` 中抽出了大约 3900 行 `run_conversation` 主体。这个循环承担：

- 构造当前 turn context。
- 组装 system prompt、记忆、技能、工具和历史消息。
- 调用模型。
- 处理流式输出。
- 解析 tool call。
- 顺序或并发执行工具。
- 写回 tool result。
- 处理 retry、failover、billing、rate limit、context overflow。
- 触发压缩、记忆同步、技能回顾和 post-turn hook。

抽象后的主流程可以理解为：

```text
User input
  -> build_turn_context()
  -> build_system_prompt()
  -> memory prefetch / context files / skills prompt
  -> model request
  -> streaming assistant output
  -> tool call detection
  -> tool guardrails
  -> tool execution
  -> tool result messages
  -> repeated model/tool loop
  -> final assistant response
  -> session persistence
  -> memory sync / skill review / compression
```

这套循环适合通用 Agent，但对 Lumina 过重。Lumina 应保留更小的主流程：

```text
User input
  -> CompanionRuntime
  -> CompanionTurnAssessment
  -> MemoryContextPack
  -> chat reply OR authorized AgentTaskManager
  -> CompanionResponse
  -> avatar / tts / memory events
```

差异点很关键：Hermes 的默认心智是“任务型 Agent”；Lumina 的默认心智必须是“陪伴型角色”。

## 3. Prompt 与上下文系统

Hermes 的 prompt 不是单个字符串，而是由多类上下文拼装：

- `agent/system_prompt.py`：构建系统提示词各部分。
- `agent/prompt_builder.py`：加载环境提示、skills prompt、context files、SOUL.md、HERMES.md、AGENTS.md、CLAUDE.md、`.cursorrules` 等。
- `agent/turn_context.py`：构造每一轮上下文，决定是否压缩、估算 token。
- `agent/context_compressor.py` 和 `agent/conversation_compression.py`：压缩历史消息、工具结果和媒体内容。
- `agent/context_engine.py`：定义可插拔上下文引擎接口。

Hermes 的上下文原则：

- 系统 prompt 是动态生成的，不是静态配置。
- 工作区规则、技能、记忆、模型能力、工具能力都可能改变 prompt。
- 历史太长时先压缩，不直接丢弃。
- 工具结果有预算，不能让单个巨大输出撑爆上下文。
- 媒体和工具结果有专门裁剪逻辑。

Lumina 可吸收的部分：

- `ContextPack` 应成为每轮 prompt 的唯一上下文载体。
- prompt 应分区：角色身份、派生角色画像、关系状态、派生用户画像、近期事件、当前情绪判断、能力边界、任务结果；原子偏好和指令不重复注入。
- 长上下文要有明确策略：最近对话滑窗 + 结构化长期记忆 + 重要 episode，而不是 embedding 主线。
- Agent 工具结果必须摘要后进入记忆和 prompt，不能把完整日志长期塞入对话。

Lumina 不应吸收的部分：

- 不做 HERMES.md / CLAUDE.md / SOUL.md 多规则文件竞争。
- 不做复杂 skills prompt 预加载。
- 不做多 provider context engine 插拔。
- 不把工具说明变成普通聊天的默认大 prompt。

## 4. 记忆系统

Hermes 的记忆由 `agent/memory_manager.py` 和 `agent/memory_provider.py` 组织。核心特点：

- `MemoryManager` 是单一集成点，避免 runtime 到处写 memory backend。
- 只允许一个外部 memory provider，避免多个 backend 冲突和 tool schema 膨胀。
- provider 可以贡献 system prompt、prefetch context、post-turn sync、tool schemas。
- 记忆上下文用 `<memory-context>` 围栏保护，防止模型把召回内容当作用户新输入。
- `StreamingContextScrubber` 会在流式输出中清理泄漏的 memory-context 标签和内部说明。
- post-turn 可以后台 sync，不阻塞主回复。

Hermes 记忆主流程：

```text
Before turn
  -> prefetch_all(user_message)
  -> build_memory_context_block(raw_context)
  -> inject into prompt with fence

During stream
  -> scrub leaked memory-context spans

After turn
  -> sync_all(user_msg, assistant_response)
  -> queue_prefetch_all(user_msg)
```

对 Lumina 的启发：

- 记忆上下文必须有明确边界，不能和用户输入混在一起。
- 原始对话和长期记忆必须分开。
- 长期记忆要有来源，最好能回溯到 turn id。
- 记忆写入失败不能破坏当轮回复，但 UI 应显示记忆写入状态。
- 记忆服务是唯一写入口，UI、Agent、provider 都不能直接写 Markdown。

Lumina 的取舍：

```text
保留：
  MarkdownMemoryStore
  MemoryService
  MemoryContextPack
  history/*.jsonl 和长期记忆分层
  turn_id source
  关系记忆和偏好记忆

拒绝：
  外部 memory provider 主线
  多后端记忆 schema 注入
  向量库/embedding 作为主线
  memory tool schema 暴露给普通聊天
```

Lumina 的记忆重点不是“召回所有事实”，而是“维持关系连续性”。因此 `items/relationship/` 的优先级应高于通用知识检索。

## 5. 工具执行系统

Hermes 的工具执行集中在 `agent/tool_executor.py`、`agent/tool_guardrails.py`、`agent/tool_dispatch_helpers.py` 和 `tools/`。它支持：

- 顺序工具执行。
- 并发工具执行。
- 工具调用中断和取消。
- 工具结果预算。
- 工具失败分类。
- 重复失败恢复提示。
- middleware hook。
- terminal post-tool-call event。
- tool search 的 scope 校验。
- destructive command 判断。
- multimodal tool result 摘要。

Hermes 工具执行主流程：

```text
Model emits tool calls
  -> validate tool name and scope
  -> apply tool request middleware
  -> guardrail decision
  -> execute sequentially or concurrently
  -> persist progress
  -> budget and summarize result
  -> append tool result message
  -> continue model loop
```

Lumina 可吸收：

- 工具必须有统一 registry。
- 写文件、删文件、移动文件、命令 cwd 必须统一过授权目录边界。
- 工具执行进度必须发 runtime event，供 UI 和角色状态消费。
- 长输出必须截断或摘要，不能直接进入长期记忆。
- 工具失败要分类成用户能理解的结果，而不是只给 traceback。

Lumina 不应吸收：

- 多 terminal backend。
- Docker/SSH/Modal/Daytona/Singularity 远程执行主线。
- 复杂 tool search 和 deferred tool 生态。
- 普通聊天默认暴露大量工具。
- 子 Agent 并行任务作为第一阶段能力。

Lumina 的工具边界应更简单：

```text
AgentTaskManager
  -> AgentRuntimeService / selected CLI backend
  -> ActionExecutor
  -> Authorized workspace root
  -> RuntimeEvent agent_step_started / agent_step_finished
  -> MemoryService record_task_result()
```

## 6. Skill 系统

Hermes 的 skill 系统分布在：

- `agent/skill_commands.py`
- `agent/skill_preprocessing.py`
- `agent/skill_bundles.py`
- `agent/skill_utils.py`
- `skills/`
- `website/scripts/generate-skill-docs.py`

能力包括：

- 扫描 skills。
- 把 skill 作为 slash command。
- 生成 invocation message。
- 支持 stacked skill commands。
- 预加载 skills prompt。
- skill 内容模板变量替换。
- inline shell 预处理。
- 技能文档站生成。

这个系统是 Hermes 自我改进的重要组成，但对 Lumina 第一阶段过重。Lumina 如果直接引入，会把产品中心从“夜希陪伴”拖向“技能市场”。

Lumina 的建议路线：

- 第一阶段不引入 skill 系统。
- Agent 能力先固定在少量内建工具：读文件、写文件、列目录、运行检查、生成报告。
- 如果未来要做“能力包”，也必须作为 `CompanionRuntime` 下的能力插件，而不是绕过伴侣入口的 slash command 体系。
- 技能不能直接修改长期记忆，只能通过 `MemoryService` 提交候选。

## 7. 桌面端和多入口

Hermes 的桌面端在 `apps/desktop/`，技术栈是 Electron + React。它有：

- chat UI。
- session 管理。
- settings。
- command palette。
- profiles。
- artifacts。
- skills UI。
- gateway UI。
- pet overlay。
- update 和 installer 辅助逻辑。

Hermes 还支持：

- CLI/TUI。
- messaging gateway。
- ACP adapter。
- cron automations。
- desktop app。

Lumina 的边界正好相反：不做多入口竞争，只保留两个本地窗口：

```text
AvatarWindow
ControlWindow
  -> same CompanionRuntime
```

Hermes 的 desktop 会话管理、pet overlay 和设置组织有参考价值，但 Electron/React 本身不应恢复。Lumina 应继续使用 PySide6，并让所有 UI 操作都订阅 runtime event。

## 8. Pet / 角色表现系统

Hermes 的 pet 系统在 `agent/pet/` 和 `apps/desktop/src/app/pet-overlay`。它包括：

- pet state。
- sprite manifest。
- local store。
- manifest fetch。
- terminal render。
- desktop overlay。
- pet generation。
- atlas extraction、背景去除、WebP 输出。

关键模块：

```text
agent/pet/constants.py
  PetState、状态别名、行索引。

agent/pet/state.py
  根据 todos / task state 推导 pet state。

agent/pet/render.py
  终端图片渲染和帧处理。

agent/pet/store.py
  安装、导出、删除、重命名 pet。

agent/pet/generate/
  从概念生成 spritesheet，清理背景，合成 atlas。
```

Lumina 已经选择图片帧角色基座，这一点和 Hermes pet 有重叠。但 Lumina 的角色不是附属装饰，而是产品主体。

Lumina 可吸收：

- manifest 驱动的状态帧。
- 状态名标准化。
- 资源缺失时 graceful fallback。
- 角色动作由 runtime event 驱动。
- 图片帧压缩和 WebP 入库。

Lumina 不应吸收：

- 终端 pet 渲染。
- 在线 petdex 下载。
- 桌面端 Electron overlay。
- 自动生成角色作为主线。

Lumina 需要强化的是“情绪和关系驱动角色动作”，而不是“任务状态驱动小宠物动画”。`CompanionTurnAssessment.avatar_cue` 应成为动作选择的上游。

## 9. Provider 与模型适配

Hermes 支持大量模型和能力 provider：

- OpenAI-compatible。
- Anthropic。
- Gemini。
- Bedrock。
- Vertex。
- Azure。
- Codex app server。
- LM Studio。
- image generation。
- video generation。
- web search。
- browser。
- TTS。
- transcription。

这证明 Hermes 是通用 Agent 平台。Lumina 不应复制 provider 数量，而应保留明确边界：

```text
LLM
  必需。

STT
  可选，关闭时文本聊天可用。

TTS
  可选，关闭时文本聊天可用。

Agent tools
  在授权目录内执行本地任务。
```

Vision、embedding、向量库、多云 provider、web search provider 都不作为 Lumina Lite 主线。

## 10. Hermes 对 Lumina 的价值矩阵

| Hermes 能力 | Lumina 结论 | 原因 |
| --- | --- | --- |
| conversation loop | 部分吸收 | 学习 turn lifecycle，但不能复制任务型 Agent 中心 |
| MemoryManager | 部分吸收 | 保留围栏、来源、后台同步思想；拒绝外部 provider 膨胀 |
| context compression | 简化吸收 | 用最近对话 + episode 摘要，不做复杂媒体压缩 |
| tool executor | 简化吸收 | 保留统一工具边界和失败分类；拒绝远程 backend |
| skill system | 暂不吸收 | 会冲淡虚拟伴侣产品中心 |
| desktop app | 只参考体验 | 技术栈不迁移，继续 PySide6 |
| pet system | 部分吸收 | manifest、状态、fallback 可参考；角色主体性要高于 pet |
| gateway | 不吸收 | 当前只做本地桌面伴侣 |
| cron | 暂不吸收 | 主动行为应先服务陪伴，不做自动化平台 |
| ACP adapter | 暂不吸收 | 会引入外部客户端中心 |
| provider catalog | 不复制 | Lumina 只保留必要 provider |

## 11. Lumina 建议目标架构

Lumina 应形成下面这条更小、更清晰的主链路：

```text
Desktop UI
  AvatarWindow
  ControlWindow
  Tray
    -> CompanionRuntime
       -> CompanionTurnAssessment
       -> MemoryService
       -> TurnService
       -> AgentTaskManager -> AgentRuntimeService
       -> CompanionResponse
       -> RuntimeEvent
    -> AvatarDirector
    -> TTS / STT providers
```

每轮对话的理想流程：

```text
1. 用户输入文本或语音转写文本。
2. CompanionRuntime 创建 turn_id。
3. CompanionTurnAssessment 判断意图、情绪、亲近度、记忆动作、回复风格、角色动作。
4. MemoryService 构造 MemoryContextPack。
5. 如果普通聊天：TurnService 组装 prompt 并调用 LLM。
6. 如果明确 Agent 任务且 Agent 模式开启：AgentTaskManager 排队，并由唯一 AgentRuntimeService 在授权目录内执行。
7. CompanionResponse 统一返回 text、emotion、avatar_motion、tts_style、memory_updates、task_state。
8. RuntimeEvent 驱动 UI、角色动作、TTS 和记忆面板刷新。
9. MemoryService 追加 raw turn；整理器把消息级证据支持的原子事实写入 profile / relationship / preference / instruction / character / episode，再派生用户画像与角色画像。
```

这条链路的核心约束：

- 输入只有一个入口：`CompanionRuntime`。
- 记忆只有一个真源：Markdown。
- 工具只有一个执行边界：授权 workspace。
- 回复只有一个出口：`CompanionResponse` / runtime event。
- 角色动作只消费 runtime event，不独立判断业务。

## 12. 伴侣化优先的功能分层

Lumina 的功能不应按“Agent 能力强弱”排序，而应按“是否增强陪伴关系”排序。

第一层：关系连续性

- 记住用户稳定事实。
- 记住用户称呼、偏好、禁忌。
- 记住“我们之间”的约定和共同经历。
- 能在后续对话自然引用，而不是机械复述。

第二层：情绪和气氛

- 每轮形成 `CompanionTurnAssessment`。
- 角色动作、语音风格和回复长度跟随当前状态。
- 用户疲惫、焦虑、兴奋、专注时，回应方式不同。

第三层：可靠行动

- 用户明确开启 Agent 模式后，能读写授权目录。
- 任务结果可检查。
- 失败时说明失败点和下一步，而不是伪装成功。
- 任务结果能沉淀到长期记忆。

第四层：扩展能力

- 更多工具。
- 更多 provider。
- 主动提醒。
- 自动化检查。
- 角色动作扩展。

功能必须从上往下建设。没有关系连续性时，工具越强越像命令行；没有情绪判断时，语音和动画只是装饰。

## 13. 分阶段文档与实现路线

### 阶段 A：文档锁定

目标：

- 把 Hermes 的可吸收机制和拒绝边界写清楚。
- 明确 Lumina 不是 Hermes clone。
- 明确 Agent 能力必须从属于虚拟伴侣体验。

交付：

- 本文档。
- `companion-product-principles.md` 增补 Hermes 参考边界。
- `companion-runtime-refactor.md` 保持当前架构真源，不把 Hermes 多入口带入主线。

### 阶段 B：伴侣核心闭环

目标：

- 每轮对话都有 assessment。
- prompt 注入关系状态。
- 回复带 emotion / avatar_motion / tts_style。
- 自动捕获稳定记忆。

验收：

- 用户说出长期偏好后，后续回复会稳定遵守。
- 用户表达产品方向后，系统写入 relationship，而不是只写 history/*.jsonl。
- UI 能看到记忆更新。

### 阶段 C：Agent 任务最小闭环

目标：

- Agent 模式明确开启。
- 授权 workspace 生效。
- 少量本地工具可执行。
- 结果以伴侣口吻汇报。

验收：

- Agent 模式关闭时不读写本地项目。
- Agent 模式开启时，普通聊天仍直接回复。
- 工具执行失败能分类并给出下一步。
- 任务结果可沉淀到 Markdown。

### 阶段 D：长期关系增强

目标：

- items/relationship/ 成为角色陪伴的核心记忆。
- episodes 记录重要阶段。
- recent_turns 只做短期上下文，不冒充长期记忆。

验收：

- 多轮对话后，夜希能自然延续“我们正在做什么”。
- 长期关系状态能被查看、编辑、修正。
- 记忆冲突不会直接覆盖旧事实，而是有来源和更新记录。

## 14. 不迁移清单

以下 Hermes 能力不进入 Lumina Lite 主线：

- Electron / React 桌面端。
- messaging gateway。
- ACP adapter。
- Docusaurus website。
- skill market / skill hub。
- 自动生成 skill 的 self-improving loop。
- 云端 terminal backend。
- Docker / SSH / Modal / Daytona / Singularity backend。
- 多 provider 大目录。
- web search 主线。
- browser automation 主线。
- Vision 主线。
- embedding / vector database 主线。
- 外部 memory provider 主线。
- 终端 pet 渲染。

这些能力不是不好，而是不符合当前 Lumina 的单一产品边界。它们一旦进入主线，会自然产生第二个中心：一个通用 Agent 平台。Lumina 要避免这个方向。

## 15. 最终判断

Hermes 给 Lumina 的最大启发不是“加更多工具”，而是：

```text
一个可信的 AI 产品必须有清晰的运行时边界、
可追溯的记忆生命周期、
受控的工具执行路径、
以及能在长任务中保持上下文的机制。
```

Lumina 需要把这些机制缩小、伴侣化、本地化：

```text
Hermes 的 Agent discipline
  -> Lumina 的 CompanionRuntime discipline

Hermes 的 memory provider lifecycle
  -> Lumina 的 Markdown relationship memory

Hermes 的 tool execution guardrails
  -> Lumina 的授权 workspace Agent 能力

Hermes 的 pet state
  -> Lumina 的角色情绪和动作反馈
```

只要这条边界守住，Lumina 就能既有执行能力，又不失去“有记忆、有温度的虚拟伴侣”这个产品中心。
