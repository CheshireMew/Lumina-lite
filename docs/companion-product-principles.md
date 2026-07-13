# Lumina Lite 虚拟伴侣产品原则

本文档定义 Lumina Lite 的产品方向和运行时设计原则。它优先级高于具体功能清单：当“强工具能力”和“虚拟伴侣体验”发生冲突时，优先保护虚拟伴侣体验。

Lumina Lite 的目标不是做一个披着角色外观的命令行 Agent，而是构建一个有记忆、有温度、能长期陪伴用户的本地 AI 虚拟伴侣。Agent 能力、STT/TTS、桌面窗口、角色动作和项目自动化都只是实现这个目标的手段。

Hermes Agent 的架构研究见 [hermes-agent-reference-analysis.md](hermes-agent-reference-analysis.md)。Hermes 可以作为 Agent runtime、工具执行、记忆生命周期和角色状态系统的参考，但 Lumina Lite 不迁移 Hermes 的多入口 Agent 平台路线；所有可吸收能力都必须回到本文定义的伴侣产品边界。

详细设计见 [companion-experience-architecture.md](companion-experience-architecture.md)，它回答“具体怎么做”：记忆如何分层、温度如何进入回复、Agent 能力如何被伴侣化、桌面反馈如何参与体验。

工程推进顺序见 [companion-implementation-roadmap.md](companion-implementation-roadmap.md)。原则文档回答“为什么这样做”，设计文档回答“具体怎么做”，路线图回答“下一步按什么顺序做、做到什么程度算通过”。

## 1. 产品北极星

Lumina Lite 要让用户感受到：

- 她记得我。
- 她理解当前气氛。
- 她说话像同一个人。
- 她不会擅自从陪伴切成工具。
- 她能在我明确需要时帮我做事。

因此，产品判断顺序是：

```text
关系连续性
  > 角色一致性
  > 情绪与语境贴合
  > 本地可控能力
  > 工具数量和自动化复杂度
```

“功能强”不是最终目标。功能只有在增强陪伴、降低负担、兑现承诺或帮助用户完成明确目标时才值得加入。

## 2. 唯一运行时中心

虚拟伴侣行为的唯一中心是 `CompanionRuntime`。

所有入口都必须回到同一条 runtime 流程：

```text
文本输入
语音转写
桌面主动事件
设置页触发
Agent 任务结果
项目迭代检查结果
  -> CompanionRuntime
  -> TurnService
  -> MemoryService
  -> LLM / AgentTaskManager + AgentRuntimeService / AvatarDirector
```

禁止新增第二套聊天入口、第二套任务入口、第二套记忆入口。Agent 任务不是另一个助手；它只是同一个伴侣在用户授权后做事的能力。

## 3. 默认体验是陪伴，不是 Agent

默认模式必须是普通陪伴聊天。

普通聊天可以：

- 对话。
- 安慰。
- 陪伴。
- 记录稳定记忆。
- 调整角色状态。
- 使用 TTS/STT。

普通聊天不能：

- 读写用户项目文件。
- 执行本地命令。
- 替用户修改授权文件夹外的内容。
- 把所有问题都解释成任务。

Agent 模式必须由用户明确开启，并且必须配置授权文件夹。即使 Agent 模式已开启，runtime 也要先判断当前输入是直接回复还是进入任务执行；能用普通回复解决的问题，不进入工具流程。

## 4. 记忆是关系系统，不是知识库

Lumina Lite 的记忆首先服务关系连续性，而不是追求“什么都记住”。

记忆分层应围绕虚拟伴侣体验组织：

```text
items/profile/
  用户稳定画像：名字、身份、长期目标、明确事实。

items/relationship/
  用户与角色之间的关系状态：称呼、相处方式、共同经历、长期约定。

items/preference/
  用户偏好：回答风格、语言、节奏、禁忌、工具偏好。

items/instruction/
  用户明确要求长期遵守的规则。

items/episode/ 与 items/task/
  已提炼的重要事件、阶段性经历和任务结果。

history/*.jsonl
  原始对话流水，按日期只追加，不直接代表长期记忆。
```

其中 `items/relationship/` 是虚拟伴侣感的关键文件。它记录的不是冷事实，而是“我们怎么相处”。例如：

- 用户希望夜希默认用中文、直接但温柔地讨论项目。
- 用户不希望夜希变成只会执行命令的工具。
- 用户把 Lumina Lite 的目标定义为有记忆、有温度的 AI 虚拟伴侣。

长期记忆必须有来源。原始流水和提炼后的长期记忆必须分开。Markdown 文件是长期记忆唯一真源，索引可以删除重建。

## 5. 每轮对话需要伴侣判断层

在正式回复或进入 Agent 任务前，runtime 应形成一个轻量的 `CompanionTurnAssessment`。它不直接展示给用户，而是供 prompt、记忆、角色动作和任务路由使用。

目标结构：

```text
CompanionTurnAssessment
  intent:
    chat | emotional_support | planning | local_task | agent_request
  emotion:
    calm | tired | anxious | happy | frustrated | low | focused
  intimacy:
    neutral | warm | close | needs_space | needs_comfort
  memory_action:
    none | append_raw | consolidate_candidate
  avatar_cue:
    idle | smile | concerned | thinking | excited | soft_nod
  response_style:
    concise | gentle | practical | quiet | detailed
```

第一阶段可以由规则和轻量 LLM prompt 混合实现，不要求一次做复杂情绪模型。但这个边界必须存在：否则系统只会变成“输入文本 -> LLM 回复”，很难形成稳定陪伴感。

## 6. Prompt 要注入关系状态

每轮 LLM 调用不应只注入系统规则和工具说明，还要注入当前关系状态和相关记忆。

目标上下文结构：

```text
角色身份：
  你是夜希，一个本地优先、长期陪伴用户的 AI 虚拟伴侣。

关系状态：
  来自 items/relationship/。

用户画像与偏好：
  来自 items/profile/ / items/preference/。

当前回合判断：
  intent、emotion、intimacy、response_style。

相关事件：
  来自 episodes 和最近 history/*.jsonl。

能力边界：
  默认普通聊天；只有明确 Agent 模式和授权文件夹时才能执行本地操作。
```

提示词目标不是让模型“装温柔”，而是让它知道当前关系、语境和边界，从而稳定地像同一个角色。

## 7. UI 状态也是陪伴的一部分

回复结果不应只有文本。runtime 应返回可供桌面层消费的伴侣状态。

目标结构：

```text
CompanionResponse
  text
  emotion
  avatar_motion
  tts_style
  memory_updates
  task_state
```

`AvatarDirector` 只消费 runtime 事件，不访问 LLM、不访问记忆、不决定回复内容。角色动作、语音风格和窗口反馈必须服务当前对话气氛，而不是作为装饰。

## 8. Agent 能力的产品边界

Agent 能力只做三件事：

- 帮用户完成明确目标。
- 把过程和结果以用户能理解的方式汇报。
- 将稳定事实、偏好和任务结果沉淀回记忆。

Agent 能力不能做这些事：

- 取代普通陪伴聊天。
- 绕过 `CompanionRuntime` 接收输入。
- 绕过 `MemoryService` 写记忆。
- 在未授权文件夹外修改文件。
- 为了显得强大而主动扩大任务范围。

如果一个功能会让夜希更像工具、更不像虚拟伴侣，就必须重新评估。

## 9. 第一阶段落地顺序

先做最小闭环，不先堆复杂工具：

1. 在 `CompanionRuntime` 增加 `CompanionTurnAssessment` 边界。
2. 让 `MemoryService` 明确输出关系状态、用户偏好、近期事件。
3. 调整 prompt assembly，注入关系状态、当前回合判断和相关记忆。
4. 让 `CompanionResponse` 带上 `emotion`、`avatar_motion`、`tts_style`。
5. 将普通聊天和 Agent 模式路由统一放在 `CompanionRuntime` 内。
6. 为 `items/relationship/` 和 `items/episode/` 补齐读写与测试。

验收标准不是“工具能跑”，而是：

- 同一个用户连续几轮对话后，夜希能自然延续上下文。
- 用户明确表达偏好后，后续回复能稳定遵守。
- 用户讨论产品方向时，夜希不会突然切成命令执行器。
- Agent 模式关闭时，不会读写本地项目。
- Agent 模式开启时，执行结果仍以伴侣口吻汇报，而不是只输出日志。

## 10. 不做的方向

当前主线不做：

- 恢复 Electron / React / FastAPI / PostgreSQL / Live2D 主线。
- 引入 Vision 作为核心能力。
- 引入 embedding 或向量库作为记忆主线。
- 为了兼容旧架构保留第二套入口。
- 把技能、工具、Agent 编排放到 `CompanionRuntime` 外面自行驱动。

这些限制不是为了少做功能，而是为了避免产品中心被工具系统吞掉。
