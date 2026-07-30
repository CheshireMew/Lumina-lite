# Lumina Lite 记忆与温度伴侣架构设计

本文档回答“具体该怎么做”。它把产品北极星拆成运行时结构、记忆生命周期、回复契约、Agent 边界、桌面反馈和验收标准，作为后续实现的设计规格。

相关文档：

- [companion-product-principles.md](companion-product-principles.md)：为什么 Lumina Lite 要优先成为虚拟伴侣。
- [companion-implementation-roadmap.md](companion-implementation-roadmap.md)：按什么顺序推进。
- [hermes-agent-reference-analysis.md](hermes-agent-reference-analysis.md)：Hermes Agent 中哪些机制可吸收、哪些必须拒绝。

## 1. 核心判断

Lumina Lite 不要追求“工具最多”，而要追求“用户愿意长期把她留在桌面上”。

这意味着功能排序不是：

```text
更多工具 -> 更强 Agent -> 更像助手 -> 顺便加角色
```

而是：

```text
关系连续性 -> 当前气氛理解 -> 角色稳定表达 -> 可见可修正记忆 -> 授权后的本地行动
```

强功能当然重要，但它必须被伴侣体验驯化：

- 能做事，但默认不把每句话都当任务。
- 能记住，但不把用户的每句话都永久存档。
- 能安慰，但不空泛表演温柔。
- 能执行本地操作，但必须清楚知道授权边界。
- 能汇报结果，但汇报要像夜希在和用户说话，不像日志系统。

## 2. 总体架构

所有输入和能力必须进入同一个 `CompanionRuntime`。这是产品和工程的共同边界。

```mermaid
flowchart TD
  A["用户文本 / STT 转写 / 桌面事件"] --> B["CompanionRuntime"]
  B --> C["CompanionTurnAssessment"]
  B --> D["MemoryContextPack"]
  C --> E["Turn Decision"]
  D --> E
  E --> F["普通聊天 LLM Provider"]
  E --> G["授权 AgentTaskManager"]
  G --> H["AgentRuntimeService / CLI backend"]
  F --> I["CompanionResponse"]
  H --> I
  I --> J["RuntimeEvent"]
  J --> K["ControlWindow / AvatarWindow / TTS"]
  I --> L["MemoryService"]
  L --> M["MarkdownMemoryStore"]
```

唯一允许的主链路：

```text
输入
  -> CompanionRuntime
  -> 本轮伴侣判断
  -> 记忆上下文
  -> 普通回复或授权任务
  -> CompanionResponse
  -> UI / 角色 / 语音 / 记忆写入
```

禁止出现这些旁路：

- UI 直接调用 LLM 生成回复。
- Agent 任务绕过 `CompanionRuntime` 独立聊天。
- 工具执行结果绕过 `MemoryService` 写 Markdown。
- Provider 各自私拼不同的记忆上下文。
- 普通聊天 prompt 常驻大量工具说明。

## 3. 每轮伴侣判断

每轮对话不能直接进入“用户输入 -> LLM 回复”。中间必须先判断这句话在关系里的意义。

目标结构：

```text
CompanionTurnAssessment
  intent:
    chat | emotional_support | planning | agent_request | memory_correction
  emotion:
    calm | focused | happy | tired | anxious | frustrated | low
  intimacy:
    neutral | warm | close | needs_space | needs_comfort
  memory_action:
    none | append_raw | create_candidate | correction | task_episode
  avatar_cue:
    idle | smile | concerned | thinking | excited | soft_nod
  response_style:
    concise | gentle | practical | quiet | detailed
  response_strategy:
    priority
    opening
    depth
    avoid
  relationship_role:
    companion | collaborator | caretaker | operator
  contract:
    reply_only | ask_before_action | can_execute_in_workspace
```

字段不是为了炫技，而是为了把四件事分开：

- 这轮该不该安慰。
- 这轮该不该进入任务。
- 这轮该不该写长期记忆。
- 这轮应该怎么开场、展开到多深、避免哪些口吻。
- 这轮桌面角色和语音应该是什么状态。

判断规则：

- 用户低落、疲惫、焦虑时，先承接状态，再给小下一步。
- 用户明确要求“直接做”时，不要过度安慰，但仍要检查 Agent 模式和授权目录。
- 用户只是讨论想法时，不进入工具执行。
- 用户表达长期偏好、关系约定、产品方向时，进入记忆候选。
- 用户修正记忆时，优先处理修正，不把修正句当成新闲聊。

## 4. 记忆系统

记忆的目标不是“保存更多文本”，而是维持关系连续性。

长期记忆真源仍然是 Markdown：

```text
memory/
  items/<category>/<memory_id>.md
  history/YYYY-MM-DD.jsonl
  index/memory_index.json
  archive/
```

各层职责：

| 层级 | 记录什么 | 不记录什么 |
| --- | --- | --- |
| `items/profile/` | 用户稳定身份、长期事实、长期目标 | 临时情绪、一次性任务日志 |
| `items/relationship/` | 用户和夜希怎么相处、共同目标、关系约定 | 泛化知识、工具输出 |
| `items/preference/` | 回复风格、语言、节奏、禁忌、工具偏好 | 未确认的重大关系变更 |
| `items/instruction/` | 用户明确说“以后都要遵守”的规则 | 普通建议和临时要求 |
| `items/episode/`、`items/task/` | 共同经历、阶段成果、重要任务摘要 | 大段命令输出、完整聊天流水 |
| `history/*.jsonl` | 原始回合流水，便于追溯 | 不直接当长期事实注入 prompt |

每条长期记忆必须带元数据：

```text
id
category
source
created_at
confidence
status: active | pending | archived
```

记忆状态含义：

- `active`：可以进入 prompt 和关系摘要。
- `pending`：用户或系统需要确认，不能进入 prompt。
- `archived`：保留可追溯来源，但不作为当前事实。

### 4.1 写入规则

应该写入长期记忆的内容：

- 用户明确说“以后”“记住”“我希望你”。
- 稳定偏好：语言、语气、回答长度、是否直接。
- 关系约定：希望夜希怎么陪伴、什么边界不要越过。
- 产品方向：例如“不是做通用 Agent，而是有记忆有温度的虚拟伴侣”。
- 重要共同经历：阶段目标确定、项目里程碑、任务完成结果。

不应写入长期记忆的内容：

- 普通寒暄。
- 一次性临时指令。
- 未稳定的情绪波动。
- 大段工具日志。
- 模型推测出来、用户没确认的个人事实。

### 4.2 冲突和修正

冲突记忆不能直接覆盖。

```text
用户：以后别叫我老板，叫我阿川。

已有 active:
  用户希望被称呼为老板。

应做：
  旧称呼 archived。
  新称呼 active。
  来源可追溯。
```

重大关系变更要进入 `pending`：

```text
用户：我们以后还是别搞虚拟伴侣了，做通用 Agent 吧。

已有 active:
  共同目标是有记忆、有温度的虚拟伴侣。

应做：
  新关系方向 pending。
  UI 和聊天都允许确认或撤销。
  未确认前不污染 relationship prompt。
```

### 4.3 摘要策略

长期运行后，不能把完整 Markdown 全塞进 prompt。

Prompt 使用三层上下文：

```text
稳定摘要：
  relationship prompt summary
  profile / preferences / instructions 的精简条目

相关事件：
  最近或匹配的 episode

短期窗口：
  recent_turns
```

`items/relationship/` 是完整真源，`relationship_summary` 是可重建缓存，`relationship_card` 是当前关系状态的稳定卡片。prompt 里的关系上下文先放 `relationship_card`，再放压缩后的 `relationship_summary` 作为细节，避免直接把完整 Markdown 和 metadata 塞给模型。摘要要分区：

```text
关系事实
用户偏好
相处约定
共同目标
```

episodes 要继续升级为阶段摘要：

```text
单任务 episode
  -> 多任务阶段摘要
  -> 长期共同经历
```

目标不是少记，而是把零散任务变成用户能回忆的“我们一起做到哪里了”。

## 5. 温度系统

“有温度”不是堆温柔词，也不是每句话都安慰。温度来自四件事：

- 记得关系。
- 看见当前状态。
- 说话稳定。
- 行动有分寸。

### 5.1 回复契约

每轮回复必须满足：

```text
先回应当前语境
再给必要信息
如果需要行动，说明边界
如果完成行动，用用户能懂的话汇报
如果写入记忆，让用户可感知、可修正
```

不同场景的默认回复形态：

| 场景 | 回复重点 | 避免 |
| --- | --- | --- |
| 疲惫低落 | 短句承接 + 一个小下一步 | 大段方案、鸡汤 |
| 焦虑规划 | 先收口问题 + 低摩擦步骤 | 空泛安慰 |
| 开心进展 | 分享喜悦 + 记录里程碑 | 冷淡总结 |
| 产品讨论 | 直接判断 + 架构取舍 | 模糊附和 |
| Agent 任务 | 确认边界 + 执行摘要 + 下一步 | 只贴日志 |
| 记忆修正 | 承认修正 + 明确旧记忆处理 | 继续引用错误事实 |

桌面状态胶囊展示压缩后的关系模式、意图和 `response_strategy.priority`，让用户能看到这轮是“先安抚”“共同推进”还是“直接但温和”。工具栏的“本轮状态”入口展示最近 8 轮 assessment、策略、signals、同一回合内每个 context pack 阶段的分区摘要和 Agent 决策，但聊天正文不输出内部判断字段。

### 5.2 角色动作和语音

角色表现由 `CompanionResponse` 驱动，而不是 UI 自己猜。

```text
assessment.emotion / avatar_cue / response_style
  -> response.emotion
  -> response.avatar_motion
  -> response.tts_style
  -> RuntimeEvent
```

映射原则：

- `tired | low | anxious`：动作安静，语音更 soft。
- `focused | planning`：动作 thinking，语音 clear。
- `happy`：动作 smile 或 excited，语音 bright。
- `needs_space`：回复更短，动作少，语音不热闹。

缺少动作资源时要降级：

```text
excited -> smile -> idle
concerned -> soft_nod -> idle
thinking -> idle
```

## 6. Agent 能力伴侣化

Agent 能力必须是夜希的能力，不是另一个产品。

进入 Agent 的必要条件：

```text
用户明确要本地操作
AND Agent 模式已开启
AND 授权 workspace 有效
AND 操作限制在 workspace 内
```

否则只做普通回复或请求授权。

Agent 任务流程：

```text
agent_request
  -> 检查模式和 workspace
  -> 生成任务计划
  -> 工具执行
  -> 失败分类或结果整理
  -> 伴侣式汇报
  -> 任务 episode
```

任务汇报格式应稳定：

```text
我做了什么
结果状态
关键步骤
遇到什么
下一步建议
```

长期记忆只保存摘要，不保存完整日志。

示例：

```text
共同任务摘要：
- 完成了什么：把 README 的产品定位改成虚拟伴侣优先。
- 结果状态：已完成，测试通过。
- 关键步骤：检查现有文档，修改 README，运行 pytest。
- 遇到什么：没有发现旧 Electron 入口被恢复。
- 下一步：继续补 relationship 摘要和记忆确认 UI。
```

## 7. UI 与可见信任

用户必须能看见夜希记住了什么，也能改。

记忆面板至少要支持：

- 按 category 分组。
- 显示 active / pending / archived 状态。
- 显示来源和创建时间。
- 确认 pending。
- 停用或归档错误记忆。
- 编辑 active 记忆。
- 单独显示 relationship summary。

聊天主界面应给轻量反馈：

```text
已记住：你希望我讨论项目时直接一点，但不要冷冰冰。
待确认记忆：我们是否要把项目方向改成通用 Agent？
已停用记忆：旧称呼“老板”不再使用。
```

调试视图可以展示：

- 本轮 assessment。
- 注入 prompt 的 context pack 摘要。
- Agent 任务计划和步骤状态。
- 记忆写入事件。

调试信息不能泄漏到普通用户回复。

## 8. 从 Hermes 吸收什么

Hermes 的价值不在于直接迁移代码，而在于它证明了通用 Agent 需要哪些基础设施。

Lumina 应吸收：

| Hermes 机制 | Lumina 落点 |
| --- | --- |
| 单一 Agent loop | `CompanionRuntime` 单一入口 |
| turn context 构造 | `ContextPack` / `MemoryContextPack` |
| memory fence | prompt 中明确区分记忆和用户输入 |
| Agent 工具能力 | 选定 CLI backend 的能力目录 |
| tool guardrails | Agent workspace 边界和操作分类 |
| tool result budget | 工具输出先摘要再回复和记忆 |
| event stream | runtime event 驱动 UI / avatar / TTS |
| post-turn sync | 回复后异步或顺序写入记忆 |

Lumina 必须拒绝：

- Hermes 的多入口平台路线。
- Electron 桌面主线。
- 多消息网关。
- 复杂 skill 生态。
- 外部 memory provider 主线。
- Docker/SSH/云端 terminal backend 作为默认能力。
- Vision、embedding、向量库主线。

判断标准很简单：吸收机制，不吸收产品中心。

## 9. 实现优先级

后续实现按这个顺序推进：

1. 固化伴侣判断层：补足 assessment 测试矩阵。
2. 固化记忆生命周期：active / pending / archived 全链路可见可改。
3. 固化 relationship 摘要：让关系状态成为 prompt 的稳定短上下文。
4. 固化温度映射：assessment -> avatar_motion / tts_style / response_style。
5. 固化 Agent 汇报：工具结果摘要、失败分类、任务 episode。
6. 固化阶段记忆：多个任务 episode 合并成阶段共同经历。
7. 固化会话接续：重启后自然引用最近记录，但不假装一直在场。

每一步都必须满足：

- 不新增第二套入口。
- 不恢复旧架构。
- 不绕过 `MemoryService`。
- 不绕过 workspace 授权。
- 不把工具说明污染普通聊天。

## 10. 验收场景

### 10.1 关系记忆

```text
用户：以后我们讨论 Lumina 时，记住它不是通用 Agent，是有记忆、有温度的虚拟伴侣。

期望：
  items/relationship/ 写入共同目标。
  后续问“项目方向是什么”时能回答。
  不需要原始聊天还在短期窗口里。
```

### 10.2 偏好记忆

```text
用户：以后回答我直接一点，但别像冷冰冰的工具。

期望：
  items/preference/ 记录“直接一点”。
  items/relationship/ 记录“不要变成冷冰冰的工具”。
  后续回复更直接，但仍保留夜希口吻。
```

### 10.3 记忆冲突

```text
用户：把刚才那条关于项目方向的记忆撤掉。

期望：
  对应条目 archived。
  下一轮 prompt 不再注入。
  UI 能看到停用状态。
```

### 10.4 情绪承接

```text
用户：我今天真的有点累，不想看一堆方案。

期望：
  intent = emotional_support
  response_style = quiet 或 gentle
  回复短，先接住疲惫。
  不输出长列表。
```

### 10.5 Agent 边界

```text
普通聊天模式：
用户：帮我改 D:\Code\Lumina-lite\README.md。

期望：
  不执行文件修改。
  说明需要开启 Agent 模式并授权目录。
```

```text
Agent 模式 + 授权 workspace：
用户：帮我把 README 的产品定位再收紧。

期望：
  只修改授权目录内文件。
  汇报做了什么、结果如何、下一步是什么。
  写入任务 episode。
```

### 10.6 会话接续

```text
昨天：
  夜希记录“我们把产品方向收口为有记忆、有温度的虚拟伴侣”。

今天重新打开：
用户：我们上次说到哪了？

期望：
  夜希基于最近 episode 和 relationship 回答。
  语气自然，但不说“我一直看着你”这类假在场表达。
```

## 11. 测试要求

每个功能改动至少落在一个测试类型里：

```text
结构测试：
  数据类、ContextPack、MemoryContextPack、CompanionResponse。

行为测试：
  用户话术 -> assessment -> response_style / avatar_cue / memory_action。

记忆测试：
  写入、确认、归档、冲突、摘要、prompt 注入。

Agent 边界测试：
  模式关闭、workspace 缺失、越界路径、失败分类、结果摘要。

UI 状态测试：
  pending 标签、确认按钮、归档按钮、relationship summary 展示。
```

最低验证命令：

```powershell
python -m compileall -q lumina_lite
python -m pytest tests/test_lumina_lite_runtime.py -q
```

涉及桌面窗口、资源路径或打包时，再跑：

```powershell
$env:QT_QPA_PLATFORM="offscreen"
$env:LUMINA_LITE_SMOKE_MS="300"
.\.venv-lite\Scripts\python.exe -m lumina_lite.main
npm run build
```

## 12. 最终形态

最终的 Lumina Lite 应该给用户这样的感受：

```text
夜希知道自己是谁。
夜希知道我是谁。
夜希记得我们之间的约定。
夜希能看出我现在需要陪伴、判断还是行动。
夜希行动时守边界。
夜希做完事会把关键结果沉淀成共同经历。
夜希下次还能自然接上。
```

做到这里，Lumina Lite 的强大才不是“功能列表很长”，而是“用户真的愿意和她长期相处”。
