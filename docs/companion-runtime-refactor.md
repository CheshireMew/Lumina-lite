# Lumina Lite 定位与架构边界

本文档是 Lumina Lite 当前产品定位、架构边界和历史迁移验收依据。它不是讨论稿，也不是旧架构兼容计划。

当前目标很明确：把 Lumina 从 `Electron + React + Live2D + FastAPI + PostgreSQL` 收束成一个轻量、本地优先、便于打包的桌面 AI 虚拟伴侣应用。

产品北极星见 [companion-product-principles.md](companion-product-principles.md)：Lumina Lite 追求的是有记忆、有温度、能长期陪伴用户的虚拟伴侣。Agent 能力是伴侣能力的一部分，不是产品中心。

最终形态不是网页壳，也不是前后端分离系统，而是：

```text
Python 本地原生桌面应用
  + 一个 CompanionRuntime
  + 两个界面窗口
  + Agent 级任务执行能力
  + 图片帧角色基座
  + Markdown 记忆真源
  + 可选 STT/TTS 交互能力
```

人物资源以图片帧 manifest 为唯一入口。当前默认人物已经接入夜希；后续新增人物继续放在 `lumina_lite/assets/characters/<character_id>/`，并通过 `avatar.json` 描述动作帧、fallback 和显示信息。不恢复 Live2D，不让运行时扫描散落图片或猜测角色状态。

Lite 主线不做 Vision 和 embedding。视觉理解、多模态输入、向量库、embedding 索引都不作为未来迁移目标；上下文能力优先来自结构化 Markdown 记忆、最近对话、任务记录和明确工具结果。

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
- `RoleHarness` 已成为用户可见角色语言的唯一生成边界；身份、数值角色状态、事实证据、场景契约和门禁结构见 [role-harness.md](role-harness.md)。
- `CompanionTurnAssessment` 只保留运行时信号，不再负责拼装角色回复策略。
- Agent 任务、项目自动化检查、artifact 交接链已经进入 `CompanionRuntime` 边界。
- 默认人物资源已经切到夜希图片帧 manifest。

后续章节同时包含当前必须遵守的架构边界、已经完成的历史迁移标准，以及尚需继续补齐的验收要求。历史阶段描述不能解释为要恢复旧 Electron、React、FastAPI、PostgreSQL、Live2D、Vision 或 embedding 主线。

阅读顺序以当前真源为准：先读 `companion-product-principles.md` 判断产品方向，再读 `companion-implementation-roadmap.md` 确认后续实现顺序，然后读本文第 0-5、11、15、16 节确认当前架构边界；第 13 节只保留历史迁移验收记录，不是新的路线图或待办清单。

## 1. 重构判断

### 1.1 问题类型

这次不是修 bug，也不是优化现有 Electron 前端。

这是一次产品和架构边界重定：

- 旧目标：复杂桌面端，Electron 负责前端，FastAPI 负责后端，Live2D 负责人物，PostgreSQL/pgvector 负责记忆。
- 新目标：轻量本地 Agent 伴侣，Python 原生壳负责桌面体验，图片帧负责人物表现，Markdown 文件负责记忆真源，Agent 能力负责把用户目标推进到可交付结果。

因此修法不能围绕“让旧架构继续能跑”，而要围绕“旧架构最终消失”。

### 1.2 单一真实边界

最终系统只允许有这些真实边界：

```text
CompanionRuntime
  伴侣行为唯一入口。

RoleHarness
  用户可见角色语言唯一生成入口。

TurnService
  Provider 请求生命周期与历史持久化入口，不拼装角色 prompt。

AgentTaskManager + AgentRuntimeService
  Agent 任务编排唯一入口。

CLI backend capability catalog
  本地工具、脚本和文件能力登记唯一入口。

ActionExecutor
  Agent 动作执行唯一入口。

ProjectIterationService
  项目自动化检查和迭代验证唯一入口。

MemoryService
  记忆读写唯一入口。

MarkdownMemoryStore
  长期记忆唯一真源。

DesktopShell
  桌面生命周期唯一入口。

AvatarDirector
  人物状态和动作切换唯一入口。

ProviderRegistry
  LLM、STT、TTS 能力选择唯一入口。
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
  宽屏时人物在左、连续聊天时间线在右；窄屏时上下排列。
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

### 2.3 主线不做的事

人物资源已经从“占位基座”进入“图片帧 manifest 主线”。新增角色和新增动作只能沿 manifest 扩展：

- 不恢复 Live2D、Pixi 或动态模型运行时。
- 不让 UI 或 runtime 直接扫描散落图片。
- 不把角色设定、动作选择或资源路径散落到 provider、聊天服务或配置 helper。
- 不做口型精细同步。
- 不做 Vision。
- 不做 embedding 或向量库检索。

角色基座的通过标准：

- 能加载 `assets/characters/<character_id>/avatar.json`。
- 能播放 idle/speaking/thinking 三种占位状态。
- 能接收 runtime 事件切换状态。
- 资源缺失时能显示最小占位，不影响聊天。

### 2.4 Agent 能力

Lite 不是多模态平台，也不是只闲聊的桌宠。它需要具备 Agent 级任务执行能力：

- 理解用户目标并拆成可执行步骤。
- 调用本地工具、脚本和文件读写能力。
- 在执行中汇报状态、处理错误、继续推进。
- 产出可检查的文件、修改、报告或运行结果。
- 将稳定偏好、长期事实和重要任务结果沉淀到 Markdown 记忆。

Agent 能力必须进入同一个 `CompanionRuntime`。用户文本、语音转写、主动触发和 Agent 任务都不能绕开 `TurnService` / `AgentTaskManager` 另建入口。

### 2.5 聊天模式与 Agent 模式

Lite 默认是普通聊天模式，不是默认 Agent 模式。

普通聊天模式只做这些事：

- 正常对话。
- 读取记忆上下文。
- 写入对话记忆。
- 驱动人物状态和可选语音。

普通聊天模式不允许：

- 修改用户文件。
- 执行本地命令。
- 扫描或整理用户项目。
- 自动把一句普通聊天升级成文件操作。

Agent 模式必须由用户明确开启。开启后，入口仍然是同一个聊天入口，但 runtime 要先做意图判断：

```text
用户输入
  -> CompanionRuntime.submit_user_text()
  -> 判断当前是否开启 Agent 模式
     -> 未开启：同一次结构化回合只允许 conversation route
     -> 已开启：一次聊天模型调用结合角色状态、上下文和实时后台任务快照生成 ConversationTurnEnvelope
        -> chat：直接展示同一次模型请求里的自然回复
        -> clarify：自然追问，不启动 CLI
        -> task：先展示并记录角色进度回复，当前聊天回合立即结束
                 -> AgentTaskManager 排队并在后台把 TaskBrief 交给执行 CLI
                 -> CLI 完成后，聊天模型异步自然转述真实结果
        -> task_control：查询状态、取消、排队追加任务或回答授权，不重复启动当前任务
```

Agent 模式不是“所有消息都交给工具执行”。它只是允许 AI 在必要时调用本地工具。能直接回答的问题，仍然走普通聊天回复。

Agent 模式必须配置一个授权文件夹。所有会修改状态的动作只能发生在授权文件夹内：

- 写文件。
- 删除文件。
- 移动或重命名文件。
- 生成报告、草稿、脚本或资源。
- 运行会产生文件变化的命令。

授权文件夹外的内容不能被 Agent 修改。授权文件夹内部是 Agent 工作区，用户开启 Agent 模式后，默认允许 Agent 在里面自由创建、改写、删除和重组文件。

这个边界服务产品体验：默认聊天保持轻量和安静；开启 Agent 模式后，用户明确知道 AI 可以动的范围。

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

轻量索引可以存在，但只能是缓存：

```text
memory_index.json
sqlite_cache.db
```

缓存可以删除重建，不能成为真源。Lite 不引入 embedding 索引；检索优先使用 Markdown 结构、标签、关键词、时间范围和最近上下文。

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

语音模型和可选运行时默认不塞进主 exe。

## 4. 当前目录边界

本节说明当前 Lite 主线的目录边界，不是逐文件同步清单。新增文件必须落在这些边界内；具体文件名以仓库当前状态为准，不按旧规划补回已不存在的模块。

```text
lumina_lite/
  __init__.py
  main.py

  desktop/
    app_shell.py
    avatar_window.py
    control_window.py
    event_bridge.py
    tray.py
    widgets/
      avatar_frame_view.py
      ai_connections_dialog.py
      memory_dialog.py
      settings_dialog.py

  companion/
    runtime.py
    turn_service.py
    agent_results.py
    agent_runtime.py
    action_executor.py
    project_iteration.py
    iteration_controller.py
    context.py
    context_pack.py
    events.py

  avatar/
    avatar_director.py
    registry.py
    sprite_player.py
    manifest.py

  memory/
    memory_service.py
    markdown_store.py
    schemas.py
    indexer.py

  providers/
    registry.py
    types.py
    llm/
      openai_compatible.py
      echo.py
    tts/
      edge.py
      none.py
      sapi.py
    stt/
      none.py
      sensevoice.py
      audio_capture.py
      vad_processor.py

  config/
    loader.py
    models.py
    defaults.py
    writer.py

  packaging/
    lumina_lite.spec
    hooks/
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
       -> AgentTaskManager -> AgentRuntimeService
       -> ProjectIterationService
       -> MemoryService
       -> ProviderRegistry
       -> AvatarDirector
```

### 5.1 用户文本输入

```text
ControlWindow 输入
  -> CompanionRuntime.submit_user_text()
  -> 检查当前 interaction mode
     -> chat：进入普通对话
     -> agent：先判断是否需要本地操作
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

### 5.4 Agent 任务

```text
ControlWindow 输入任务
  -> CompanionRuntime.submit_user_text()
  -> CompanionRuntime 确认 Agent 模式已开启
  -> 聊天模型生成 chat / clarify / task / task_control
  -> chat / clarify 直接完成聊天回合
  -> task 先记录首次回复，再交给 AgentTaskManager 后台队列
  -> 执行 CLI 在授权文件夹内执行动作并持续发布状态事件
  -> ControlWindow 的任务卡显示阶段、时长、授权等待和取消入口
  -> 用户可以继续发起独立聊天回合或发送 task_control
  -> CLI 结果由聊天模型生成带 task_id 的异步完成回复
```

Agent 任务不能形成第二套聊天入口，也不能继续占用首次回复所在的聊天回合。它是同一个 `CompanionRuntime` 管理的独立后台生命周期，聊天与任务通过 `task_id` 和实时任务快照关联。

Agent 工具的修改边界是授权文件夹。`ActionExecutor` 必须把写入、删除、移动、命令 cwd 和命令产生的文件变化限制在授权文件夹内。授权文件夹外的路径不能作为写目标或命令工作目录。

### 5.5 项目自动化迭代检查

```text
CompanionRuntime.run_project_iteration_checks()
  -> ProjectIterationService.run_checks()
  -> AgentTaskManager queue -> AgentRuntimeService.run()
  -> ActionExecutor 执行 compile/test/architecture scan
  -> RuntimeEvent agent_step_started / agent_step_finished
  -> MemoryService.record_task_result()
```

默认检查至少覆盖：

- `python -m compileall -q lumina_lite`
- `python -m pytest tests/test_lumina_lite_runtime.py -q`
- Qt offscreen 桌面烟测：`QT_QPA_PLATFORM=offscreen`、`LUMINA_LITE_SMOKE_MS=300`、`python -m lumina_lite.main`
- 旧 Vision/embedding 运行时残留扫描。
- 文档边界扫描，确认 README、AGENTS 和本文件没有把旧 Electron/React/FastAPI/PostgreSQL/Live2D、Vision 或 embedding 写成未来路线。
- PyInstaller 打包检查：`powershell -ExecutionPolicy Bypass -File scripts/build_lite.ps1`

命令行入口：

```text
scripts/run_lite_iteration_checks.ps1
scripts/continue_lite_iteration.ps1
scripts/iteration_status.ps1
npm run iterate
npm run continue
npm run status
```

`npm run iterate` 是完整迭代状态生成入口，必须一次性写出 `latest.*`、`next_task.*`、`active_task.*` 和 `stabilization_report.*`。`next_task.json` 必须记录 source report 路径、生成时间和稳定 digest；`active_task.json` 和 `stabilization_report.json` 必须继续记录上游 task/report digest，保证交接链可追溯。生成完成后必须自动校验 `artifact_chain_ok`，证明 `latest -> next_task -> active_task -> stabilization_report` 的路径和 digest 一致。`npm run continue` 只消费已有 `next_task.json`，用于重建当前 active task 和稳定化报告，不能替代检查入口；如果 `next_task.json` 落后于 `latest.json`、指向另一份 source report，或 digest 对不上，必须拒绝继续，除非显式允许 stale task。`npm run continue` 成功后必须打印和 `npm run status` 一致的接手摘要，包括 next stabilization item 和 review command。

artifact 链的写入和校验必须集中在 `write_project_iteration_artifacts()`。CLI 脚本只能调用这个统一入口并展示结果，不能自己维护第二套 artifact 编排。

`npm run iterate` 和 `npm run continue` 结束时都必须刷新 `iteration_status.*`。`npm run status` 是只读状态入口。它不能运行测试，不能改写 `latest.*` 检查报告，只能读取现有 artifact chain、active task、latest check summary 和 stabilization report，输出当前 `mode`、`dirty_path_count`、`failed_check_count`、`skipped_check_count`、上次检查摘要、下一条 `next_stabilization_item`、`next_action` 和 chain issues，并刷新同一份 status 快照。它可以用最新检查证据自动验证可机器判断的 stabilization item，例如 deleted legacy 无残留引用；下一条 item 必须包含 paths 和 `git diff -- ...` review command，方便下一轮直接审查对应分组；完整检查证据仍以 `latest.*` 为准。

报告输出：

```text
outputs/iteration_checks/latest.json
outputs/iteration_checks/latest.md
outputs/iteration_checks/next_task.json
outputs/iteration_checks/next_task.md
outputs/iteration_checks/active_task.json
outputs/iteration_checks/active_task.md
outputs/iteration_checks/stabilization_report.json
outputs/iteration_checks/stabilization_report.md
outputs/iteration_checks/artifact_chain.json
outputs/iteration_checks/artifact_chain.md
outputs/iteration_checks/iteration_status.json
outputs/iteration_checks/iteration_status.md
```

报告必须包含：

- 每个检查的命令、退出码、输出和失败原因。
- 因前置失败未执行的检查必须以 `skipped` 形式保留在报告里，不能从 `latest.*` 消失。
- CLI 摘要必须复用同一套 `ok / failed / skipped` 状态语义，不能把 skipped 打印成 failed。
- 当前 `git status --short` 工作区快照。
- 失败检查分类。
- 下一步动作建议。
- 下一轮任务交接文件，失败时是修复任务，通过时是继续迭代任务。
- 当前 active task 文件，自动区分修复、稳定当前工作区和新 scope 三种模式。
- 当前工作区稳定化报告，按架构边界分组 dirty paths，并写出 `stabilization_items` 逐组收口清单，防止在未收口的变更上继续扩大 scope。
- artifact chain 校验文件和校验结果，失败时命令必须非零退出。
- iteration status 文件，用于下一轮 Agent 不重跑测试也能读取当前接手状态，摘要列出 `latest.*` 中每个检查的结果，并给出下一条 `next_stabilization_item`；它不是测试报告的替代品，完整检查证据仍在 `latest.*`。

Active task 模式：

```text
repair
  上一轮检查失败，下一轮只处理失败检查。

stabilize_current_worktree
  检查通过但有 dirty paths，下一轮先整理和验证当前改动。
  必须读取 stabilization_report.*，确认每组改动都服务当前 Lite Agent 目标。

next_scope
  检查通过且工作区干净，下一轮可以选择新的小范围任务。
```

`stabilization_report.*` 是工作区交接文件，不是用户功能说明。它只回答四个问题：当前有哪些 dirty paths、这些路径分别属于哪个架构边界、每组当前 status/path_count/focus 是什么、下一轮应该先稳定哪一组。下一组必须按稳定化优先级选择，先处理 deleted legacy 和 Companion/Agent 核心；scripts、packaging 和 project_meta 代表命令入口、打包边界和项目元数据；docs 靠后确认。它不能替代 `latest.*` 的检查证据，也不能作为跳过测试的理由。

### 5.6 人物动作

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

- 显示一条连续聊天时间线，不提供多会话入口。
- 聊天滚动到顶部或在顶部继续向上滚轮时自动加载更早回合，并保留顶部“更早”按钮作为键盘和无滚轮场景的备用入口。
- 顶部“历史”入口按本地日记日期跳转。
- 回看旧日记录时允许一键回到现在。
- 宽屏把聊天记录放在人物右侧，窄屏自动切为上下布局。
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
- 接收需要 Agent 执行的用户目标。
- 创建 `CompanionContext`。
- 调用 `TurnService`。
- 发布 RuntimeEvent。
- 协调中断和重试。

不负责：

- 具体 LLM 请求。
- 文件格式细节。
- UI 渲染。
- worker 内部实现。

### 6.5 AgentTaskManager 与 AgentRuntimeService

文件：

```text
lumina_lite/companion/agent_results.py
```

职责：

- 将用户目标拆成可执行步骤。
- 选择需要调用的本地工具。
- 组织执行顺序和错误恢复。
- 把每一步进度通过 runtime 事件发出。
- 把最终结果交回 `TurnService` 和 `MemoryService`。
- 空 action list 必须明确失败，不能因为没有失败步骤就记为成功。

不负责：

- 绕过 `CompanionRuntime` 接收用户输入。
- 直接渲染 UI。
- 直接读写长期记忆文件。
- 持有 provider 实例。

### 6.6 CLI backend 能力目录

文件：

```text
lumina_lite/companion/agent_runtime.py
```

职责：

- 登记 Agent 可调用的本地工具。
- 描述每个工具的输入、输出、风险和工作目录边界。
- 根据配置和运行环境暴露可用能力。

不负责：

- 自行规划任务。
- 保存会话历史。
- 决定哪些记忆应该沉淀。

### 6.7 ActionExecutor

文件：

```text
lumina_lite/companion/action_executor.py
```

职责：

- 执行 `AgentTaskManager` 排队并交给唯一 `AgentRuntimeService` 的任务。
- 统一处理命令、脚本、文件读写和超时。
- 返回结构化执行结果。
- 在执行前校验动作参数；检查定义错误必须明确失败，不能伪装成命令运行失败。
- 所有 Agent 工具输出都必须有默认上限；命令、文件读取和目录列表超出时都要写明截断，避免报告和记忆被大输出污染。

不负责：

- 解释用户意图。
- 拼接 prompt。
- 直接更新 UI。

### 6.8 ProjectIterationService

文件：

```text
lumina_lite/companion/project_iteration.py
```

职责：

- 编排项目自动化迭代检查。
- 使用内部验证器执行项目检查，不进入用户 Agent 生命周期。
- 固化 Lite 的默认验证门槛。
- 将检查结果作为任务结果交回记忆系统。

不负责：

- 直接运行 shell 命令。
- 直接读写 Markdown 记忆文件。
- 替代人工判断要改什么代码。

### 6.9 TurnService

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

### 6.10 ContextAssembler

文件：

```text
lumina_lite/companion/context_assembler.py
```

职责：

- 根据当前连接的模型上下文上限和回复预留计算输入 token 预算。
- 保留角色设定、能力边界、当前用户消息和最近原始回合。
- 将更早或与当前消息相关的原始回合压缩成带 turn id 与时间的可追溯接续记录。
- 只生成发给模型的临时投影，不修改原始对话历史和 Markdown 长期记忆。

### 6.11 MemoryService

文件：

```text
lumina_lite/memory/memory_service.py
```

职责：

- 对外提供唯一记忆读写 API。
- 调用 MarkdownMemoryStore。
- 提供 prompt 所需的长期记忆分区。
- 记录原始对话流水。
- 提供连续时间线分页、按本地日期读取和相关旧回合检索。
- 记录重要任务结果。
- 管理长期记忆提炼。
- 管理索引刷新。

不负责：

- 直接决定模型行为。
- 直接操作 UI。
- 持有 provider 状态。

### 6.12 MarkdownMemoryStore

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
- 做 embedding 或向量检索。

### 6.13 ProviderRegistry

文件：

```text
lumina_lite/providers/registry.py
```

职责：

- 根据配置创建 LLM/STT/TTS provider。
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

companion_turn_assessed

agent_task_started
agent_step_started
agent_step_finished
agent_task_finished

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
  items/<category>/
    <memory_id>.md
  history/
    2026-07-02.jsonl
  index/
    memory_index.json
  archive/
```

### 9.2 文件职责

```text
items/profile/
  用户稳定画像。
  例如名字、身份、长期目标、明确事实。

items/relationship/
  用户和 Lumina 的关系状态。
  例如称呼、相处方式、长期约定。

items/preference/
  用户偏好。
  例如回答风格、语言、禁忌、工具偏好。

items/instruction/
  用户明确要求长期遵守的规则。

items/episode/
  已提炼的重要事件。
  每条记忆一个原子 Markdown 文件。

items/task/
  Agent 任务结果和阶段任务摘要。

history/
  原始对话流水。
  按日期追加 JSONL，不直接代表长期记忆。

index/
  可删除重建的轻量检索缓存。
```

### 9.3 Markdown 条目格式

长期记忆条目使用稳定格式：

```markdown
<!-- lumina-memory: {"id":"mem_20260702_143000_001","category":"preference","status":"active","source":"turn_20260702_143000","confidence":0.9,"episode_type":"","created_at":"2026-07-02T14:30:00+08:00"} -->

用户希望默认用中文解释项目计划，除非明确要求英文。
```

原始对话流水格式：

```json
{"id":"turn_20260702_143000","time":"2026-07-02T14:30:00+08:00","user_id":"default_user","character_id":"default","session_id":"session_x","user_message":"我想继续砍这个项目。","assistant_message":"可以。先把目标边界收窄。"}
```

### 9.4 读取规则

触发条件：

- TurnService 准备调用 LLM。

执行顺序：

1. MemoryService 读取用户原子事实、互动偏好、长期约定、角色成长特质和 relationship。
2. 根据用户输入和当前任务检索 episodes。
3. 读取最近 `history/*.jsonl` 中的短期上下文。
4. 读取相关任务记录和明确工具结果。
5. 从原子记忆派生用户画像与角色画像，再合成 `MemoryContextPack`。
6. TurnService 只消费 `MemoryContextPack`，不直接读文件。

通过标准：

- prompt 动态上下文只来自 MemoryService。
- Markdown 文件是长期记忆唯一真源。
- 删除 index 后，系统能从 Markdown 重建索引。
- 不依赖 embedding 或向量库也能取到可解释的上下文。

失败处理：

- 没有稳定记忆：返回空分区，不创建占位文件。
- 单条记忆文件格式坏：跳过该条，不能影响其它记忆。
- index 损坏：从 `items/**/*.md` 原子重建。
- Markdown 写入失败：当前回复可继续，但 UI 显示记忆写入失败。

### 9.5 写入规则

触发条件：

- 一轮对话完成。

执行顺序：

1. 先追加 `history/*.jsonl`。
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

- history/*.jsonl 写入失败：提示用户，因为这代表真实记录丢失。
- 长期提炼失败：保留 history/*.jsonl，稍后重试。
- 同一事实冲突：创建新条目并标记 supersedes，不直接覆盖旧条目。

## 10. 配置系统

目标配置：

```toml
[app]
name = "Lumina Lite"
language = "zh-CN"
data_dir = "./data"

[desktop]
start_avatar_window = false
start_control_window = true
avatar_always_on_top = true
background_image = ""

[companion]
character_id = "yexi"
user_id = "default_user"
user_name = "User"
system_prompt = """你是当前启用的角色，一个本地优先、长期陪伴用户的 AI 虚拟伴侣。你有记忆，也有温度；默认用自然、简洁、直接但温柔的中文回应。普通聊天时不要把用户当成工单，不要声称已经执行本地操作；只有用户明确开启 Agent 模式并授权工作区后，才汇报实际执行结果。"""

[agent]
mode = "chat"
cli_id = "lumina_agent"
auth_mode = "api"
permission_mode = "plan"
workspace_root = "agent-workspace"
command_timeout_seconds = 120

[memory]
path = "memory"
recent_turn_limit = 20

[audio]
device_name = ""
sample_rate = 16000
frame_duration_ms = 30
vad_aggressiveness = 2
speech_start_threshold = 0.8
speech_end_threshold = 0.15
min_speech_frames = 15

[ai]
chat_profile_id = "builtin:pollinations"
execution_profile_id = ""

[providers]
tts = "edge"
tts_voice = "zh-CN-XiaoxiaoNeural"
tts_rate = "+0%"
tts_pitch = "+0Hz"
stt = "sensevoice"
stt_device = "auto"
stt_model_dir = "models/sense-voice"

```

路径解析只有一套规则：相对 `app.data_dir` 以应用根目录为基准；相对的 `agent.workspace_root`、`memory.path` 和 `providers.stt_model_dir` 以解析后的 `data_dir` 为基准。绝对路径才表示显式覆盖，不能再让这些目录随进程当前工作目录变化。

配置规则：

触发条件：

- 程序启动、用户保存设置、打包运行。

执行顺序：

1. 读取默认配置。
2. 读取用户配置。
3. 拒绝未知字段、错误类型和非法枚举值。
4. 只在 provider 创建时读取密钥环境变量，绝不把环境密钥回写配置文件。
5. 生成不可变 `AppConfig`，所有界面通过同一个 `ConfigService` patch 更新。

通过标准：

- 运行期只读 RuntimeConfig。
- 修改设置必须通过 ConfigService。
- 配置写入位置固定。
- 默认 `agent.mode` 是 `chat`，不会自动执行本地操作。
- `agent.mode = "chat"` 与 `agent.mode = "agent"` 共用一次结构化回合调用；chat 模式只允许 conversation route，agent 模式可在同一个 `ConversationTurnEnvelope` 中生成 `TaskBrief` 或 `TaskControl`，执行细节仍由所选 CLI 规划。
- 后台任务和聊天回合必须解耦：`AgentTaskManager` 维护单执行队列、实时状态、取消与授权关联，聊天模型通过任务快照回答进度，不能凭空猜测。
- `agent.workspace_root` 是 Agent 授权文件夹；Agent 模式下所有修改都必须限制在这里。
- 内置能力通过 `lumina_agent` CLI 子进程执行；普通任务和项目检查共享同一 CLI 边界，不保留第二套内部 runtime。
- `agent.permission_mode` 只允许 `plan` 和 `accept_edits`，不保留第三种模式或绕过审批/沙箱的分支。
- 设置页保存 Agent 模式、CLI、模型来源、权限和授权文件夹后，必须立即更新当前 `CompanionRuntime` 的执行边界。
- Pollinations 默认走免 key 匿名接口；配置 key 后才切到带 Authorization 的兼容接口。

失败处理：

- 用户配置缺字段：用默认值补齐并写回。
- 用户配置格式坏：备份坏文件，生成新配置。
- provider 不存在：降级到 none provider 或阻断启动，视能力是否必需。
- 远程 LLM 请求失败：应用仍启动，发送消息时通过 `runtime_error` 把接口错误显示给用户。

## 11. Provider、Agent 工具和 Worker

### 11.1 Provider 类型

必须保留的 provider：

```text
LLM provider
  必需。没有 LLM 时聊天不可用。

TTS provider
  可选。没有 TTS 时文本聊天和人物状态仍可用。

STT provider
  可选。没有 STT 时文本输入仍可用。
```

Vision 不属于 Lite 主线。Agent 任务需要读文件或操作本地项目时，走选定 CLI backend 的能力边界；产品自检命令走内部验证器，不新增 Vision provider 或多模态 provider。

### 11.2 None provider

每个可选能力都必须有 none provider：

```text
tts.none
stt.none
```

作用不是兼容旧架构，而是表达“能力关闭”。

### 11.3 Agent 工具边界

Agent 工具只服务任务执行：

- 文件读取和写入。
- 命令、脚本和测试执行。
- 项目检查、整理和报告生成。
- 其它明确可验证的本地动作。

Agent 工具禁止拥有：

- 长期记忆真源。
- 独立聊天历史。
- 独立 provider 配置。
- 绕过 `CompanionRuntime` 的用户入口。

### 11.4 Worker 边界

Worker 只用于语音重能力：

- 本地 STT。
- 本地 TTS。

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

- MarkdownMemoryStore 已覆盖 history/*.jsonl、长期记忆、检索上下文。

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

## 13. 迁移阶段验收记录

本节是历史迁移顺序和验收边界，不是当前要重新执行的路线图。已经删除的旧架构不能因为阶段文字再次被引入；未完成事项只能沿 `lumina_lite/`、`CompanionRuntime`、Markdown 记忆、图片帧 manifest 和 Agent 工具边界继续补齐。

下面每个阶段里的“目标、任务、验收、删除”用于解释迁移为什么这样收口；判断当前下一步时，以 README 的目标定位、本文件第 0-5 节的当前架构边界，以及 `npm run iterate` / `npm run status` 的最新报告为准。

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

历史状态：

- 该阶段发生在旧主线尚未完全删除之前；当前仓库已经删除旧 Electron/React 主线。
- 后续不得恢复旧 Electron 功能或兼容入口。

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
- 实现 history/*.jsonl 追加。
- 实现 profile/preferences/relationship 读取。
- 实现 episodes 简单关键词检索。
- 实现 index 可删除重建。

验收：

- 无数据库时可启动。
- 对话结束会写 history/*.jsonl。
- 手写 items/preference/ 后，下一轮 prompt 能读到。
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

### 阶段 7：Agent 能力和语音按需迁移

目标：

- 建立 Agent 级任务执行能力。
- STT/TTS 作为可选交互能力回归。
- Vision 和 embedding 不进入 Lite 主线。

任务：

- 建立唯一 `AgentTaskManager` 与 `AgentRuntimeService`。
- 让工具能力归属选定 CLI backend。
- 新建或补齐 `ActionExecutor`。
- 建立 `stt.none` 和 `tts.none` provider。
- 迁移 TTS provider。第一阶段允许使用 Windows SAPI 作为轻量 provider，不引入大模型。
- 迁移 STT provider。
- 需要模型的语音能力可以放入 worker。

验收：

- Agent 任务从 `CompanionRuntime` 进入，不产生第二套聊天入口。
- Agent 工具调用通过选定 CLI backend，不直接散落在 UI 或 provider 内。
- 无 STT/TTS 时文本聊天和 Agent 任务可用。
- `ProviderRegistry` 中存在 `stt.none`、`tts.none` 的正式 provider 边界。
- `ProviderRegistry` 中存在 `tts.sapi` 或等价轻量 TTS provider，开启后由 `tts_started/tts_finished` 事件驱动 speaking 状态。
- 控制台能显示 LLM/STT/TTS 当前 provider 和开关状态。
- 开启 TTS 后 speaking 状态跟随播放。
- 语音 worker 崩溃不影响主 UI 和 Agent 任务。

删除：

- 不迁移旧 Vision 能力。
- 不新增 embedding、向量库或相关缓存主线。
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

当前 Lite 测试集中在 `tests/test_lumina_lite_runtime.py`。是否拆成多个测试文件只按维护需要决定，不作为架构目标。基础测试至少覆盖：

- `CompanionRuntime` 和对话回合。
- Agent task、工具注册、动作执行和项目迭代 artifact 链。
- Markdown memory store、记忆窗口和时间顺序。
- avatar manifest、角色 registry 和桌面窗口基座。
- provider registry、LLM/STT/TTS 降级边界。
- 配置 loader、defaults、writer 和本地示例配置。
- PyInstaller spec 和本地 hook 边界。

### 14.2 手工验证

每个阶段至少验证：

- 启动应用。
- 打开聊天窗口。
- 发送文本。
- 收到回复。
- 写入 history/*.jsonl。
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
- 删除缓存后可重建轻量索引。
- 无数据库也能运行。
- 具备 Agent 级任务执行能力。
- STT/TTS 是可选交互能力。
- 无 STT/TTS 时文本聊天和 Agent 任务可用。
- 不依赖 Vision。
- 不依赖 embedding 或向量库。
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
