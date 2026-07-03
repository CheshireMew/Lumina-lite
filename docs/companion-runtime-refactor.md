# Lumina Lite 本地原生重构计划

本文档是 Lumina 后续重构的唯一执行边界。它不是讨论稿，也不是兼容计划。

新的目标很明确：把 Lumina 从 `Electron + React + Live2D + FastAPI + PostgreSQL` 收束成一个轻量、本地优先、便于打包的 AI 伴侣应用。

最终形态不是网页壳，也不是前后端分离系统，而是：

```text
Python 本地原生桌面应用
  + 一个 CompanionRuntime
  + 两个界面窗口
  + 图片帧角色基座
  + Markdown 记忆真源
  + 可选重能力 worker
```

人物形象本轮只做基座，不处理具体 IP 资源、不生成动作帧、不绑定正式角色设定。后续拿到正身图后，再单独设计角色资源、动作拆分、表情状态和视觉风格。

## 0. 当前状态

截至当前重构阶段，以下结果已经落地：

- 默认启动入口已经切到 `scripts/start_lite.ps1`。
- 默认构建入口已经切到 `scripts/build_lite.ps1`。
- 旧 Electron/React 前端目录已删除。
- 旧 FastAPI 后端目录已删除。
- 旧 PostgreSQL/pgvector 记忆主线已删除。
- 旧 Live2D/Pixi 运行时和资源已删除。
- 旧 Node 依赖已从 `package.json` 和 `package-lock.json` 移除。
- 当前产品代码只保留 `lumina_lite/`、Lite 配置、Lite 脚本和 Lite 测试。

本文档后续章节仍保留完整迁移计划和删除标准，用作验收依据。

## 1. 重构判断

### 1.1 问题类型

这次不是修 bug，也不是优化现有 Electron 前端。

这是一次产品和架构边界重定：

- 旧目标：复杂桌面端，Electron 负责前端，FastAPI 负责后端，Live2D 负责人物，PostgreSQL/pgvector 负责记忆。
- 新目标：轻量本地伴侣，Python 原生壳负责桌面体验，图片帧负责人物表现，Markdown 文件负责记忆真源。

因此修法不能围绕“让旧架构继续能跑”，而要围绕“旧架构最终消失”。

### 1.2 单一真实边界

最终系统只允许有这些真实边界：

```text
CompanionRuntime
  伴侣行为唯一入口。

TurnService
  对话回合唯一入口。

MemoryService
  记忆读写唯一入口。

MarkdownMemoryStore
  长期记忆唯一真源。

DesktopShell
  桌面生命周期唯一入口。

AvatarDirector
  人物状态和动作切换唯一入口。

ProviderRegistry
  LLM、STT、TTS、Vision 等能力选择唯一入口。
```

不再允许 Electron 前端、FastAPI router、worker、UI 组件各自拼自己的业务流程。

## 2. 最终产品形态

### 2.1 两种界面

最终保留两个界面，不是只做桌宠。

```text
AvatarWindow
  透明角色窗口。
  桌面常驻。
  负责人物显示、拖动、置顶、简单气泡、状态反馈。

ControlWindow
  完整聊天控制台。
  类似现在的主界面。
  负责聊天记录、输入、语音按钮、功能按钮、设置、记忆查看。
```

两个窗口共用同一个 `CompanionRuntime`。它们只是不同显示层，不是两套程序。

### 2.2 窗口状态

必须支持三种运行状态：

```text
1. 只显示透明角色窗口。
2. 透明角色窗口 + 聊天控制台同时显示。
3. 只显示聊天控制台，隐藏角色窗口。
```

托盘菜单至少支持：

- 打开聊天。
- 显示或隐藏角色。
- 角色窗口置顶开关。
- 静音开关。
- 打开设置。
- 退出应用。

角色窗口双击默认打开聊天控制台。

### 2.3 第一阶段不做的事

人物形象 IP 暂时不处理。当前只做接口和占位能力：

- 不生成正式角色图。
- 不设计最终动作集。
- 不做正式表情拆分。
- 不做口型精细同步。
- 不做 Live2D 兼容。

第一阶段只要求角色基座可用：

- 能加载一个占位帧目录。
- 能播放 idle/speaking/thinking 三种占位状态。
- 能接收 runtime 事件切换状态。
- 资源缺失时能显示最小占位，不影响聊天。

## 3. 技术选型

### 3.1 桌面壳

推荐使用：

```text
Python + PySide6
```

选择理由：

- 透明窗口、置顶、托盘、拖动、系统菜单成熟。
- 图片帧动画简单，不需要 Pixi、Canvas、Live2D runtime。
- 聊天控制台、设置面板、表格、按钮都能直接做。
- 现有后端主要是 Python，迁移后可以少一层进程和 HTTP 边界。
- 打包成本低于 Electron，最终体积更容易控制。

不选择 Electron：

- Electron 会继续保留 Node、Chromium、React、IPC、Vite、electron-builder 这一整套重量。
- 对当前目标来说，Web 前端已经不是必要能力。
- 继续保留 Electron 会让“轻量级”变成口号。

不优先选择 Tauri：

- Tauri 可以更轻，但仍然保留 Web 前端心智。
- 如果继续使用 React，大量旧前端状态和接口会被自然保留下来，容易半迁移。
- 当前项目后端已是 Python，Rust 壳会增加另一套工程边界。

不选择 Tkinter：

- 做透明角色和完整控制台都能做，但复杂界面体验和维护性差。
- 设置页、记忆查看、聊天体验容易变得粗糙。

### 3.2 内部通信

最终主流程不使用 HTTP 作为内部业务边界。

推荐：

```text
Qt Signal / Python async queue / 本地 EventBus
```

只有在需要让 worker 单独进程运行时，才使用：

```text
subprocess + stdin/stdout JSON lines
或
本地 websocket
```

内部对话流程不再通过 FastAPI router 调自己。

### 3.3 记忆存储

长期记忆唯一真源使用 Markdown 文件。

可选索引可以存在，但只能是缓存：

```text
memory_index.json
embeddings.cache
sqlite_cache.db
```

缓存可以删除重建，不能成为真源。

### 3.4 打包

推荐第一目标：

```text
PyInstaller on Windows
```

目标产物：

```text
LuminaLite/
  LuminaLite.exe
  data/
  assets/
  config/
  runtimes/
  models/
```

模型和重能力 runtime 默认不塞进主 exe。

## 4. 目标目录

推荐最终目录：

```text
lumina_lite/
  __init__.py
  main.py

  desktop/
    __init__.py
    app_shell.py
    avatar_window.py
    control_window.py
    tray.py
    theme.py
    widgets/
      chat_panel.py
      input_bar.py
      settings_panel.py
      memory_panel.py
      status_bar.py

  companion/
    __init__.py
    runtime.py
    turn_service.py
    context.py
    context_pack.py
    events.py
    emotion.py
    proactive.py
    transcript.py

  avatar/
    __init__.py
    avatar_director.py
    sprite_player.py
    manifest.py
    fallback_assets.py

  memory/
    __init__.py
    memory_service.py
    markdown_store.py
    schemas.py
    retrieval.py
    consolidation.py
    indexer.py

  providers/
    __init__.py
    registry.py
    types.py
    llm/
      base.py
      pollinations.py
      openai_compatible.py
    tts/
      base.py
      edge.py
      none.py
    stt/
      base.py
      none.py
    vision/
      base.py
      none.py

  workers/
    __init__.py
    process_host.py
    protocol.py

  config/
    __init__.py
    loader.py
    models.py
    defaults.py

  packaging/
    pyinstaller.spec
    build_windows.ps1
```

旧目录迁移完成后应删除：

```text
app/
core/              # 若只服务 Electron/TS runtime，迁移后删除
python_backend/    # 迁移完成后删除或缩成不再使用的历史目录前先整体清理
public/
dist/
dist-electron/
dist_backend/
```

如果某些 Python 能力仍有价值，迁到 `lumina_lite/` 下的明确模块后删除旧文件，不保留 re-export。

## 5. 总体运行架构

```text
main.py
  -> DesktopShell
       -> AvatarWindow
       -> ControlWindow
       -> TrayController
  -> CompanionRuntime
       -> TurnService
       -> MemoryService
       -> ProviderRegistry
       -> AvatarDirector
```

### 5.1 用户文本输入

```text
ControlWindow 输入
  -> CompanionRuntime.submit_user_text()
  -> TurnService.run_turn()
  -> MemoryService.build_context()
  -> LLM provider stream
  -> RuntimeEvent assistant_delta
  -> ControlWindow 追加显示
  -> EmotionService 判断状态
  -> AvatarDirector 切换动作
  -> MemoryService.record_turn()
  -> MemoryService.schedule_consolidation()
```

### 5.2 语音输入

```text
ControlWindow 或热键触发录音
  -> STT provider 转文字
  -> CompanionRuntime.submit_user_text()
  -> 进入同一条文本回合流程
```

语音输入不能形成第二套对话入口。

### 5.3 主动行为

```text
ProactiveService 触发
  -> CompanionRuntime.submit_system_nudge()
  -> TurnService.run_turn()
```

主动行为也必须进入同一个 TurnService。

### 5.4 人物动作

```text
RuntimeEvent thinking_started
  -> AvatarDirector.set_state("thinking")

RuntimeEvent assistant_stream_started
  -> AvatarDirector.set_state("speaking")

RuntimeEvent emotion_changed("happy")
  -> AvatarDirector.play_once("happy")

RuntimeEvent turn_finished
  -> AvatarDirector.set_state("idle")
```

AvatarDirector 不访问 LLM、不访问记忆、不决定回复内容。

## 6. 模块职责

### 6.1 DesktopShell

文件：

```text
lumina_lite/desktop/app_shell.py
```

职责：

- 创建 Qt 应用。
- 初始化托盘。
- 创建两个窗口。
- 连接 runtime 事件。
- 管理应用退出。
- 管理配置热加载。

不负责：

- 拼 prompt。
- 读写记忆正文。
- 调 LLM。
- 决定人物情绪。

### 6.2 AvatarWindow

文件：

```text
lumina_lite/desktop/avatar_window.py
```

职责：

- 显示透明窗口。
- 显示当前人物帧。
- 支持拖动、置顶、隐藏、显示。
- 显示轻量气泡。

不负责：

- 决定该播什么动作。
- 读取角色 manifest。
- 调用 LLM/TTS/STT。

### 6.3 ControlWindow

文件：

```text
lumina_lite/desktop/control_window.py
```

职责：

- 显示聊天记录。
- 提供输入框。
- 提供语音按钮。
- 提供设置入口。
- 提供记忆查看入口。
- 显示运行状态。

不负责：

- 保存真实会话历史作为模型上下文。
- 直接修改 Markdown 文件。
- 直接调用 provider。

### 6.4 CompanionRuntime

文件：

```text
lumina_lite/companion/runtime.py
```

职责：

- 作为伴侣行为唯一入口。
- 接收文本、语音转写、主动触发。
- 创建 `CompanionContext`。
- 调用 `TurnService`。
- 发布 RuntimeEvent。
- 协调中断、重试、会话重置。

不负责：

- 具体 LLM 请求。
- 文件格式细节。
- UI 渲染。
- worker 内部实现。

### 6.5 TurnService

文件：

```text
lumina_lite/companion/turn_service.py
```

职责：

- 处理一轮完整对话。
- 构建 context pack。
- 调用 LLM provider。
- 流式输出 assistant 文本。
- 调用记忆记录。
- 触发情绪分析。

这是唯一允许调用 LLM chat/completion 的业务模块。

### 6.6 MemoryService

文件：

```text
lumina_lite/memory/memory_service.py
```

职责：

- 对外提供唯一记忆读写 API。
- 调用 MarkdownMemoryStore。
- 构建 prompt 所需记忆上下文。
- 记录原始对话流水。
- 管理长期记忆提炼。
- 管理索引刷新。

不负责：

- 直接决定模型行为。
- 直接操作 UI。
- 持有 provider 状态。

### 6.7 MarkdownMemoryStore

文件：

```text
lumina_lite/memory/markdown_store.py
```

职责：

- 读写 Markdown 文件。
- 保证文件路径规范。
- 保证 front matter 格式。
- 提供按类型读取能力。

不负责：

- 判断哪些内容重要。
- 生成总结。
- 调 embedding。

### 6.8 ProviderRegistry

文件：

```text
lumina_lite/providers/registry.py
```

职责：

- 根据配置创建 LLM/STT/TTS/Vision provider。
- 对外返回稳定接口。
- 处理 provider 不可用时的降级。

不负责：

- 伴侣状态。
- 会话历史。
- 记忆语义。
- UI 状态。

## 7. 事件模型

统一事件结构：

```python
@dataclass
class RuntimeEvent:
    type: str
    payload: dict
    created_at: datetime
```

核心事件：

```text
runtime_ready
runtime_error

turn_started
turn_interrupted
turn_finished

user_message_recorded
assistant_message_started
assistant_message_delta
assistant_message_finished

emotion_changed
avatar_motion_requested

tts_started
tts_finished
stt_started
stt_finished

memory_turn_recorded
memory_item_created
memory_index_rebuilt
```

事件规则：

触发条件：

- 任一模块需要通知其它模块状态变化时。

执行顺序：

1. 业务模块只发布事件。
2. UI 模块订阅事件并刷新显示。
3. AvatarDirector 订阅事件并切换人物状态。
4. 日志模块订阅事件并落日志。

通过标准：

- UI 不直接调用业务内部方法来“偷状态”。
- AvatarWindow 不知道 LLM 和 MemoryService。
- ControlWindow 不知道具体 provider。

失败处理：

- 如果事件负载不足，补事件字段。
- 如果两个模块都在保存同一份状态，选一个作为真源，另一个改成订阅者。
- 如果事件只是为了兼容旧接口，删除旧接口后删除该事件。

## 8. 图片帧角色基座

### 8.1 资源目录

```text
data/characters/default/
  avatar.json
  idle/
    000.png
    001.png
  speaking/
    000.png
    001.png
  thinking/
    000.png
    001.png
  fallback.png
```

### 8.2 avatar.json

```json
{
  "character_id": "default",
  "display_name": "Lumina",
  "default_motion": "idle",
  "fallback_image": "fallback.png",
  "motions": {
    "idle": {
      "path": "idle",
      "fps": 8,
      "loop": true
    },
    "speaking": {
      "path": "speaking",
      "fps": 12,
      "loop": true,
      "fallback": "idle"
    },
    "thinking": {
      "path": "thinking",
      "fps": 8,
      "loop": true,
      "fallback": "idle"
    }
  }
}
```

### 8.3 角色规则

触发条件：

- runtime 发出情绪、说话、思考、中断、结束事件。

执行顺序：

1. AvatarDirector 接收事件。
2. 判断目标 motion。
3. SpritePlayer 检查 motion 是否存在。
4. 存在则播放目标 motion。
5. 不存在则按 fallback 链回退。
6. fallback 也不存在则显示 fallback.png。

通过标准：

- 没有正式人物 IP 图时，应用仍能启动。
- 人物资源缺失不影响聊天控制台。
- 所有动作切换只通过 AvatarDirector。

失败处理：

- 单个 motion 缺失：退回 idle。
- idle 缺失：显示 fallback.png。
- fallback.png 缺失：显示内置纯色占位图。
- manifest 无法解析：禁用 AvatarWindow，但 ControlWindow 和聊天继续可用。

## 9. Markdown 记忆系统

### 9.1 记忆目录

```text
data/memory/
  profile.md
  relationship.md
  preferences.md
  instructions.md
  episodes/
    2026-07.md
  raw_turns/
    2026-07-02.md
  index/
    memory_index.json
    embeddings.cache
```

### 9.2 文件职责

```text
profile.md
  用户稳定画像。
  例如名字、身份、长期目标、明确事实。

relationship.md
  用户和 Lumina 的关系状态。
  例如称呼、相处方式、长期约定。

preferences.md
  用户偏好。
  例如回答风格、语言、禁忌、工具偏好。

instructions.md
  用户明确要求长期遵守的规则。

episodes/
  已提炼的重要事件。
  按月份或主题分文件。

raw_turns/
  原始对话流水。
  只追加，不直接代表长期记忆。

index/
  可删除重建的检索缓存。
```

### 9.3 Markdown 条目格式

长期记忆条目使用稳定格式：

```markdown
## 2026-07-02 14:30 | preference | confidence: 0.90

- id: mem_20260702_143000_001
- source: raw_turns/2026-07-02.md#turn_143000
- status: active
- tags: [writing, style]

用户希望默认用中文解释项目计划，除非明确要求英文。
```

原始对话流水格式：

```markdown
## turn_20260702_143000

- time: 2026-07-02T14:30:00+08:00
- user_id: default_user
- character_id: default

### User

我想继续砍这个项目。

### Assistant

可以。先把目标边界收窄。
```

### 9.4 读取规则

触发条件：

- TurnService 准备调用 LLM。

执行顺序：

1. MemoryService 读取 profile、relationship、preferences、instructions。
2. 根据用户输入检索 episodes。
3. 读取最近 raw_turns 中的短期上下文。
4. 合成 `MemoryContextPack`。
5. TurnService 只消费 `MemoryContextPack`，不直接读文件。

通过标准：

- prompt 动态上下文只来自 MemoryService。
- Markdown 文件是长期记忆唯一真源。
- 删除 index 后，系统能从 Markdown 重建索引。

失败处理：

- profile 缺失：创建空文件。
- 某个 episodes 文件格式坏：跳过该文件并记录错误。
- index 损坏：删除并重建。
- Markdown 写入失败：当前回复可继续，但 UI 显示记忆写入失败。

### 9.5 写入规则

触发条件：

- 一轮对话完成。

执行顺序：

1. 先追加 raw_turns。
2. 再把本轮加入待提炼队列。
3. consolidation 判断是否值得沉淀。
4. 值得沉淀时写入 profile、preferences、relationship 或 episodes。
5. 写入后标记 source。
6. 后台刷新 index。

通过标准：

- 原始流水和长期记忆分开。
- 长期记忆有来源。
- consolidation 失败不影响主聊天。

失败处理：

- raw_turns 写入失败：提示用户，因为这代表真实记录丢失。
- 长期提炼失败：保留 raw_turns，稍后重试。
- 同一事实冲突：创建新条目并标记 supersedes，不直接覆盖旧条目。

## 10. 配置系统

目标配置：

```toml
[app]
name = "Lumina Lite"
language = "zh-CN"
data_dir = "./data"

[desktop]
start_avatar_window = true
start_control_window = true
avatar_always_on_top = true

[companion]
character_id = "default"
user_id = "default_user"
user_name = "User"

[memory]
store = "markdown"
path = "./data/memory"
recent_turn_limit = 20
enable_embedding_index = false

[providers]
llm = "pollinations"
llm_model = "openai-fast"
llm_base_url = "https://gen.pollinations.ai/v1"
llm_api_key = ""
llm_temperature = 0.7
tts = "none"
stt = "none"
vision = "none"

[packaging]
portable_mode = true
```

配置规则：

触发条件：

- 程序启动、用户保存设置、打包运行。

执行顺序：

1. 读取默认配置。
2. 读取用户配置。
3. 环境变量只覆盖密钥和路径。
4. 校验路径和 provider。
5. 生成不可变 RuntimeConfig。

通过标准：

- 运行期只读 RuntimeConfig。
- 修改设置必须通过 ConfigService。
- 配置写入位置固定。
- Pollinations 默认走免 key 匿名接口；配置 key 后才切到带 Authorization 的兼容接口。

失败处理：

- 用户配置缺字段：用默认值补齐并写回。
- 用户配置格式坏：备份坏文件，生成新配置。
- provider 不存在：降级到 none provider 或阻断启动，视能力是否必需。
- 远程 LLM 请求失败：应用仍启动，发送消息时通过 `runtime_error` 把接口错误显示给用户。

## 11. Provider 和 Worker

### 11.1 Provider 类型

必须保留的 provider：

```text
LLM provider
  必需。没有 LLM 时聊天不可用。

TTS provider
  可选。没有 TTS 时文本聊天和人物状态仍可用。

STT provider
  可选。没有 STT 时文本输入仍可用。

Vision provider
  可选。没有 Vision 时对话和记忆仍可用。
```

### 11.2 None provider

每个可选能力都必须有 none provider：

```text
tts.none
stt.none
vision.none
```

作用不是兼容旧架构，而是表达“能力关闭”。

### 11.3 Worker 边界

Worker 只用于重能力：

- 本地 STT。
- 本地 TTS。
- 本地 Vision。
- 未来可能的 embedding。

Worker 禁止拥有：

- 会话历史。
- 长期记忆真源。
- 伴侣状态。
- UI 状态。

Worker 规则：

触发条件：

- 某个 provider 需要重依赖、模型常驻、独立进程隔离。

执行顺序：

1. ProviderRegistry 读取配置。
2. 判断 provider 是否需要 worker。
3. WorkerHost 启动进程。
4. 通过稳定协议发请求。
5. provider 返回业务结果。

通过标准：

- Worker 崩溃不拖垮主 UI。
- Worker 不写 Markdown 记忆。
- Worker 不直接发 UI 事件。

失败处理：

- Worker 启动失败：能力降级。
- Worker 请求超时：中断本次能力调用。
- Worker 多次崩溃：禁用该 provider 并提示用户。

## 12. 旧架构删除范围

### 12.1 Electron / React

最终删除：

```text
app/main/
app/renderer/
core/backend/
core/stt/
core/voice/
public/
index.html
vite.config.mts
tsconfig.json
eslint.config.mjs
postcss.config.js
tailwind.config.js
package.json
package-lock.json
```

迁移规则：

触发条件：

- PySide6 的 AvatarWindow、ControlWindow、runtime 事件和基础聊天跑通。

执行顺序：

1. 确认 ControlWindow 覆盖聊天输入、消息显示、设置入口。
2. 确认 AvatarWindow 覆盖透明角色基座。
3. 确认 Python runtime 直接启动，不依赖 Electron 启动后端。
4. 删除 Electron/React 文件。
5. 删除 npm 构建脚本。

通过标准：

- 仓库不需要 `npm install` 即可运行主应用。
- 主应用启动不依赖 Chromium。
- `rg "electron|React|Vite|Live2D|pixi"` 在产品代码中无命中。

失败处理：

- 如果某个前端功能没迁完，不保留 Electron 入口；把功能列入 ControlWindow 待迁移清单。
- 如果某个 TypeScript helper 有价值，用 Python 重写后删除原文件。

### 12.2 FastAPI / Router

最终删除或退出主链路：

```text
python_backend/main.py
python_backend/routers/
python_backend/core/api/
```

迁移规则：

触发条件：

- CompanionRuntime 能直接处理文本对话和事件分发。

执行顺序：

1. 找出 router 调用的真实业务服务。
2. 把仍需要的业务能力迁到 `lumina_lite/`。
3. UI 改为直接调用 runtime。
4. 删除 router。

通过标准：

- 主应用不启动 uvicorn。
- 内部业务调用不经过 HTTP。
- 没有 `/companion/*`、`/memory/*` 这种内部产品 API 作为主入口。

失败处理：

- 如果外部调试仍需要 API，另做 dev-only debug server，默认不启动。
- 如果某个 router 只剩转发作用，直接删除。

### 12.3 PostgreSQL / pgvector

最终删除：

```text
provider_drivers/memory_postgres/
memory.factory 中的 PostgresDriver
PostgreSQL lifecycle bus
docker-compose.yml 中的 postgres 依赖
config 中 memory.postgres
```

迁移规则：

触发条件：

- MarkdownMemoryStore 已覆盖 raw_turns、长期记忆、检索上下文。

执行顺序：

1. 新建 MarkdownMemoryStore。
2. MemoryService 改为只依赖 MarkdownMemoryStore。
3. 写一次性导出脚本，把数据库记忆导成 Markdown。
4. 验证导出结果。
5. 删除 Postgres driver 和配置。

通过标准：

- Markdown 文件是唯一真源。
- 没有数据库也能启动和聊天。
- 删除 index 后能重建检索缓存。

失败处理：

- 导出失败：保留导出脚本和错误报告，但主架构不继续依赖 PostgreSQL。
- 历史数据无法完整迁移：把无法迁移部分输出到 `data/migration_failed/`，不保留运行时兼容层。

### 12.4 Live2D / Pixi

最终删除：

```text
app/renderer/core/avatar/live2d/
public/libs/live2dcubismcore.min.js
public/libs/pixi-live2d-display-cubism4.min.js
pixi-live2d-display
pixi.js
Live2D 配置项
```

迁移规则：

触发条件：

- SpritePlayer 可播放占位帧，并能响应 runtime 事件。

执行顺序：

1. 建立 avatar manifest。
2. 建立 SpritePlayer。
3. 建立 AvatarDirector。
4. ControlWindow 和 AvatarWindow 改为消费角色状态事件。
5. 删除 Live2D 相关代码和依赖。

通过标准：

- 人物显示不依赖 Live2D runtime。
- 动作状态只通过图片帧 manifest。
- 缺少正式 IP 资源不影响启动。

失败处理：

- 旧 Live2D 动作无法等价迁移：记录为新 IP 设计需求，不保留 Live2D。
- 口型无法精细同步：第一阶段降级为 speaking 循环。

## 13. 迁移阶段

### 阶段 0：锁定新路线

目标：

- 本文档成为唯一重构路线。
- 旧文档中 Electron、Live2D、PostgreSQL 必须保留的判断全部作废。

任务：

- 更新 `docs/companion-runtime-refactor.md`。
- 后续实现以本文档为准。

验收：

- 文档明确写出 Python 本地原生双窗口架构。
- 文档明确写出 Markdown 是记忆真源。
- 文档明确写出人物 IP 暂不处理，只做基座。

### 阶段 1：建立 Python 原生基座

目标：

- 新建 `lumina_lite/`。
- 应用能以 Python 入口启动。
- 能打开 ControlWindow 和 AvatarWindow。

任务：

- 添加 PySide6 依赖。
- 新建 `lumina_lite/main.py`。
- 新建 DesktopShell。
- 新建 AvatarWindow，占位透明窗口。
- 新建 ControlWindow，包含消息区和输入框。
- 新建托盘菜单。

验收：

- `python -m lumina_lite.main` 能启动。
- 不启动 Electron。
- 输入框能触发一条本地 echo 回复。
- 透明角色窗口能显示占位图。

删除：

- 本阶段不删除旧 Electron，避免基座未成时断主线。
- 但不能新增旧 Electron 功能。

### 阶段 2：建立 CompanionRuntime

目标：

- 所有新 UI 输入进入 CompanionRuntime。
- 建立 runtime 事件流。

任务：

- 新建 `CompanionRuntime`。
- 新建 `TurnService`。
- 新建 `RuntimeEvent`。
- ControlWindow 订阅事件显示消息。
- AvatarDirector 订阅事件切状态。

验收：

- ControlWindow 不直接调用 provider。
- AvatarWindow 不知道用户输入内容。
- 一轮对话有 turn_started、assistant_delta、turn_finished。

删除：

- 不迁移旧 HTTP API。
- 如果需要临时 mock，用新 runtime 内 mock provider，不从旧 router 借路。

### 阶段 3：迁移 LLM 能力

目标：

- 新 runtime 能调用至少一个远程 LLM。

任务：

- 新建 ProviderRegistry。
- 新建 LLM provider interface。
- 迁移 Pollinations 或 OpenAI-compatible driver。
- 支持流式输出。
- 设置页能选择 provider 和 key。

验收：

- 文本聊天能真实调用 LLM。
- 没有 FastAPI 中转。
- TurnService 是唯一 LLM 调用点。

删除：

- 迁完的旧 LLM driver 不保留旧导出。
- 旧 router 中只为 LLM 服务的入口进入删除清单。

### 阶段 4：建立 Markdown 记忆

目标：

- Markdown 作为记忆唯一真源。

任务：

- 新建 MarkdownMemoryStore。
- 新建 MemoryService。
- 实现 raw_turns 追加。
- 实现 profile/preferences/relationship 读取。
- 实现 episodes 简单关键词检索。
- 实现 index 可删除重建。

验收：

- 无数据库时可启动。
- 对话结束会写 raw_turns。
- 手写 preferences.md 后，下一轮 prompt 能读到。
- 删除 index 后能重建。

删除：

- 新链路不再调用 PostgresDriver。
- 旧 PostgreSQL 记忆进入待删除清单。

### 阶段 5：聊天控制台补齐

目标：

- ControlWindow 替代现有 React 主界面的核心使用价值。

任务：

- 聊天记录显示。
- 输入框、发送按钮、停止按钮。
- provider 设置。
- 记忆查看。
- 语音能力开关占位。
- 运行状态显示。

验收：

- 用户不需要 Electron 界面也能完成日常聊天和设置。
- 真实历史来自 MemoryService，而不是 UI 自己存。

删除：

- React 中对应功能不再继续维护。

### 阶段 6：角色基座补齐

目标：

- 图片帧人物基座可用。

任务：

- avatar manifest loader。
- SpritePlayer。
- AvatarDirector。
- idle/speaking/thinking 占位资源。
- 透明窗口拖动和置顶。

验收：

- LLM 思考时进入 thinking。
- 回复流式输出时进入 speaking。
- 回合结束回到 idle。
- 资源缺失时能降级。

删除：

- 不再新增 Live2D 相关功能。

### 阶段 7：语音和重能力按需迁移

目标：

- STT/TTS/Vision 作为可选能力回归。

任务：

- 建立 none provider。
- 迁移 TTS provider。第一阶段允许使用 Windows SAPI 作为轻量 provider，不引入大模型。
- 迁移 STT provider。
- 迁移 Vision provider。
- 需要模型的能力放入 worker。

验收：

- 无 STT/TTS/Vision 时文本聊天可用。
- `ProviderRegistry` 中存在 `stt.none`、`tts.none`、`vision.none` 的正式 provider 边界。
- `ProviderRegistry` 中存在 `tts.sapi` 或等价轻量 TTS provider，开启后由 `tts_started/tts_finished` 事件驱动 speaking 状态。
- 控制台能显示 LLM/STT/TTS/Vision 当前 provider 和开关状态。
- 开启 TTS 后 speaking 状态跟随播放。
- worker 崩溃不影响主 UI。

删除：

- 旧 worker 只在能力迁完后删除。
- 旧 worker 控制协议不保留兼容层。

### 阶段 8：打包和便携模式

目标：

- 产出轻量 Windows 可运行包。

任务：

- PyInstaller spec。
- 构建脚本。
- portable data_dir。
- 首次启动生成配置和目录。
- 可选模型目录不进主包。

验收：

- 解压后可运行。
- 不需要 npm。
- 不需要 PostgreSQL。
- 不需要系统级服务。
- `scripts/build_lite.ps1` 能产出 `dist_lite/LuminaLite/LuminaLite.exe`。

删除：

- electron-builder 配置。
- npm 构建链路。
- dist-electron 产物规则。

### 阶段 9：旧架构清理

目标：

- 旧架构不再存在。

任务：

- 默认启动入口 `start_lumina.ps1`、`start_lumina.bat` 切到 Lite。
- 默认构建入口 `build_release.ps1`、`npm run build` 切到 Lite。
- `package.json` 删除 Electron/React/Vite 依赖和 electron-builder 配置。
- `package-lock.json` 同步为无 Node 依赖状态。
- 删除 Electron/React。
- 删除 FastAPI 主链路。
- 删除 PostgreSQL 记忆。
- 删除 Live2D/Pixi。
- 删除旧构建脚本。
- 删除旧 generated types。
- 更新 README。

验收：

- `.\start_lumina.ps1` 不启动 PostgreSQL、FastAPI、Electron、Vite。
- `npm run build` 只调用 `scripts/build_lite.ps1`。
- `rg "electron|Electron|react|React|vite|Live2D|pixi|PostgreSQL|pgvector|FastAPI|uvicorn"` 在产品代码中无旧架构命中。
- 主应用从 `python -m lumina_lite.main` 启动。
- 打包脚本只走 Python。
- README 只描述新架构。

## 14. 测试策略

### 14.1 基础测试

必须新增：

```text
tests/test_runtime_turn.py
tests/test_markdown_memory_store.py
tests/test_memory_service.py
tests/test_avatar_manifest.py
tests/test_provider_registry.py
tests/test_config_loader.py
```

### 14.2 手工验证

每个阶段至少验证：

- 启动应用。
- 打开聊天窗口。
- 发送文本。
- 收到回复。
- 写入 raw_turns。
- 打开或隐藏角色窗口。
- 退出应用无残留进程。

### 14.3 打包验证

打包阶段必须验证：

- 新目录解压后能运行。
- 没有 C 盘强依赖。
- `data/` 可放在应用目录。
- 删除 `index/` 后能重建。
- 没有 PostgreSQL 服务也能运行。

## 15. 完成定义

只有同时满足以下条件，才算重构完成：

- 主应用是 Python 本地原生桌面应用。
- 有透明角色窗口。
- 有完整聊天控制台。
- 两个窗口共用同一个 CompanionRuntime。
- 人物形象暂时只有基座，但接口完整。
- 文本聊天可用。
- Markdown 是长期记忆唯一真源。
- 删除缓存后可重建索引。
- 无数据库也能运行。
- STT/TTS/Vision 是可选能力。
- 无 STT/TTS/Vision 时文本聊天可用。
- 主应用不依赖 Electron。
- 主应用不依赖 React。
- 主应用不依赖 FastAPI 内部主链路。
- 主应用不依赖 PostgreSQL/pgvector。
- 主应用不依赖 Live2D/Pixi。
- 能打包成 Windows 可运行包。
- README、启动脚本、构建脚本都指向新架构。
- 旧架构文件被删除，而不是闲置。

## 16. 执行原则

每一步都按根因收口。

如果两个模块能做同一件事，先确定唯一真实边界，再迁移所有调用点，最后删除旧边界。

如果旧模块只剩“兼容旧路径”的作用，直接删除。

如果某功能服务新目标，迁到新边界后保留。

如果某功能不服务新目标，删除。

如果迁移中遇到暂时无法等价保留的功能，记录为新架构待办，不保留旧架构入口。

最终目标不是“还能用”，而是：

```text
旧 Electron/React/Live2D/FastAPI/PostgreSQL 主架构已经不存在。
```
