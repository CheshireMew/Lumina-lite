# Lumina Lite

## 目标定位

Lumina Lite 的定位是一个轻量、本地优先、便于打包的 AI 虚拟伴侣。

这里的 Lite 指的是去掉重型主线，而不是削弱成普通聊天窗口。它要保留的是桌面陪伴、聊天控制台、Markdown 记忆和本地 Agent 任务执行；要删除的是旧前端、旧后端、旧数据库、旧 Live2D 运行时，以及围绕 Vision/embedding/向量库形成的重型主线。

产品北极星不是“工具最多的 Agent”，而是“有记忆、有温度、能长期陪伴用户的虚拟伴侣”。Agent 能力、语音、角色动作和项目自动化都必须服务这个目标。详细原则见 [docs/companion-product-principles.md](docs/companion-product-principles.md)。

详细设计见 [docs/companion-experience-architecture.md](docs/companion-experience-architecture.md)。它把记忆、温度、Agent 边界、桌面反馈和验收场景串成一个可实现闭环。

工程推进路线见 [docs/companion-implementation-roadmap.md](docs/companion-implementation-roadmap.md)。它把伴侣原则拆成阶段、验收场景和下一批实现顺序。

Hermes Agent 只作为参考架构研究使用，具体可吸收机制和拒绝迁移的边界见 [docs/hermes-agent-reference-analysis.md](docs/hermes-agent-reference-analysis.md)。

当前重构方向已经从 `Electron + React + Live2D + FastAPI + PostgreSQL` 收束为：

```text
Python 本地原生桌面应用
  + 透明角色窗口
  + 完整聊天控制台
  + CompanionRuntime
  + Agent 级任务执行能力
  + 图片帧角色基座
  + Markdown 记忆真源
  + 可选 STT/TTS 交互能力
```

默认人物形象已经接入夜希，后续新增人物继续走图片帧 manifest，不恢复 Live2D 主链路。

Lite 主线不做 Vision 和 embedding。视觉、多模态理解、向量库和 embedding 索引都不是未来扩展方向；需要长期上下文时，优先使用结构化 Markdown 记忆、最近对话、明确的任务记录和工具执行结果。

后续计划只围绕已有边界补强，不另开多模态、数据库或 Web 前端路线：

- 先稳定伴侣体验：关系记忆、当前气氛判断、角色一致性和自然的桌面反馈。
- 稳定 `CompanionRuntime` 内的 Agent 任务执行，让目标拆解、工具调用、错误恢复和结果汇报可检查。
- 把记忆、偏好、任务结果稳定沉淀到 Markdown，而不是引入数据库或向量索引。
- 把桌面体验、人物帧、可选语音输入输出和 PyInstaller 打包流程做稳，不恢复旧架构兼容层。

## 当前状态

已落地的新基座：

- `lumina_lite/`：Python 原生应用基座。
- `CompanionRuntime`：伴侣行为唯一入口。
- `CompanionTurnAssessment`：每轮对话的意图、情绪、亲近度、记忆动作、角色动作和回复风格判断。
- `AvatarWindow`：透明角色窗口基座。
- `avatar registry`：扫描 `assets/characters/*/avatar.json`，支持用户切换人物形象。
- `ControlWindow`：聊天控制台基座。
- `MarkdownMemoryStore`：Markdown 记忆真源。
- `OpenAICompatibleLLMProvider`：由已绑定聊天连接驱动的远程 LLM provider。
- `none` STT/TTS provider：语音能力关闭时的正式降级边界。
- `edge` TTS provider：在线 Edge TTS，默认语音输出。
- `sapi` TTS provider：Windows 自带语音能力，作为备用方案。
- `sensevoice` STT provider：麦克风采集、VAD 分句和 SenseVoice 离线转写。
- `scripts/build_lite.ps1`：PyInstaller 打包入口。

旧 Electron/React/FastAPI/PostgreSQL/Live2D 主线已经从默认产品代码中删除。后续只在 [docs/companion-runtime-refactor.md](docs/companion-runtime-refactor.md) 中保留历史迁移边界说明。

## 新目录

```text
lumina_lite/
  main.py
  desktop/      PySide6 桌面窗口、托盘、设置和记忆面板
  companion/    CompanionRuntime、TurnService、Agent 任务、事件
  avatar/       图片帧角色基座
  memory/       Markdown 记忆、结构化检索
  providers/    LLM/STT/TTS provider
  config/       lite 配置加载和写入
  packaging/    PyInstaller spec

config/
  lumina-lite.example.toml

scripts/
  setup_lite_env.ps1
  start_lite.ps1
  build_lite.ps1
```

## 安装 Lite 环境

依赖安装在项目内 `.venv-lite`，pip 缓存在 `.pip-cache`，避免占用 C 盘作为主要工作目录。

```powershell
powershell -ExecutionPolicy Bypass -File scripts\setup_lite_env.ps1
```

## 配置 LLM

默认 provider 是 Pollinations，走原来的免 key 匿名接口：

```text
https://text.pollinations.ai/openai
```

默认模型是 `openai-fast`，不填 key 也能直接发送文本消息。

如果你要切到带 key 的兼容接口，可以用环境变量提供 key：

```powershell
$env:LUMINA_LITE_LLM_API_KEY="your_api_key_here"
```

也可以复制并编辑：

```powershell
Copy-Item config\lumina-lite.example.toml config\lumina-lite.toml
```

## 语音输出

默认使用 `edge`。这会调用 Edge TTS 在线合成，默认音色是 `zh-CN-XiaoxiaoNeural`，质量比 Windows SAPI 更自然，但需要网络。

Windows SAPI 仍可在设置里选择为 `sapi`，它不需要网络，但声音比较像系统朗读。

当前语音播放是同步的，但运行在后台对话线程里，不会卡住 Qt 主界面。后续如果迁入更重的 TTS，再放入独立 worker。

## 语音输入

默认 STT provider 是 `sensevoice`。麦克风按钮会启动本机麦克风采集，VAD 检测到一句话结束后交给 SenseVoice 转写，转写文本会走同一个 `CompanionRuntime` 聊天入口。

首次使用时如果缺少模型，SenseVoice 模型会下载到项目目录下：

```text
data/models/sense-voice/
```

依赖由 Lite 环境脚本安装，pip 缓存仍放在项目 `.pip-cache`：

```powershell
powershell -ExecutionPolicy Bypass -File scripts\setup_lite_env.ps1
```

如果麦克风不是系统默认设备，可以在设置页 `Voice` 里填写设备名；留空时使用系统默认麦克风。

## Agent 能力

Lumina Lite 不是只负责闲聊的聊天窗口。当前和后续的能力重点都是 Agent 级任务执行：理解用户目标、拆解步骤、调用本地工具、读写项目文件、执行脚本、整理结果，并把稳定偏好和任务事实沉淀到 Markdown 记忆。

Agent 能力必须进入同一个 `CompanionRuntime`，不能新增第二套聊天入口。runtime 只连接 `AgentRuntimeService`，具体执行由 backend 承接：第三方 CLI 优先接入 `claude_code` / `codex_cli`，现有本地工具执行收口为 `local_tools` backend。详细边界见 [docs/agent-cli-architecture.md](docs/agent-cli-architecture.md)。

### 聊天模式与 Agent 模式

Lumina Lite 默认运行在普通聊天模式。普通聊天模式只负责对话、记忆和语音交互，不读写用户项目文件，不执行本地命令，也不尝试替用户修改文件。

Agent 模式必须由用户明确开启。开启后，用户仍然从同一个聊天入口输入需求，但 runtime 要先判断这句话应该直接回复，还是需要进入 Agent 任务。能用普通回复解决的问题，仍然直接回复；只有需要查文件、改文件、运行脚本或整理本地结果时，才进入 Agent 任务。

这个判断不是靠另一套聊天入口，也不是只靠快捷命令。Agent 模式会先让 LLM 输出结构化决策：`reply` 表示直接回复用户，`agent` 表示把目标交给 `AgentRuntimeService`。结构化决策无法解析时，回落到普通聊天，不直接执行本地操作。

Planner 对 `local_tools` 和第三方 CLI 的要求不同：`local_tools` 必须带结构化 `actions`；`claude_code` / `codex_cli` 可以只带 `goal`，由 CLI 根据原始用户消息自行规划执行。

Agent 模式需要一个明确的授权文件夹。Agent 只能修改这个文件夹里面的内容；写入、删除、移动、生成文件、运行会产生文件变化的命令，都必须限制在这个授权文件夹内。授权文件夹外的内容不能被 Agent 修改。授权文件夹内部则视为用户给 Agent 的工作区，允许 Agent 自由创建、改写、删除和重组文件。

面向用户的 `local_tools` backend 只提供授权文件夹内的读写、列目录、移动和删除能力，不注册 shell/命令执行工具。第三方 CLI backend 必须以授权文件夹作为工作目录，并通过 Lumina 的统一事件和结果格式回到同一轮对话。当前第三方入口已经拆成 `ClaudeCodeBackend` 和 `CodexCliBackend`，前者默认使用 `claude --output-format stream-json --input-format stream-json --print`，后者默认使用 `codex exec -`。stdout JSON、stderr、文本增量和工具权限问题会先归一成 Lumina 事件；桌面 UI 收到权限请求后，会通过 `CompanionRuntime.answer_agent_permission()` 把用户选择写回 CLI stdin。

Agent CLI 可用性通过 `CompanionRuntime.capability_snapshot()["agent"]` 暴露。设置页展示当前引擎的默认命令与覆盖规则；窗口启动只检查当前模式真正需要的聊天连接、Agent CLI、Agent 连接和授权文件夹，不再无差别检查 Node、Git、Claude 与 Codex。

AI 连接统一保存在 `[ai]`：内置模板只提供默认值，用户连接保存密钥和聊天、Claude Code、Codex 各自的协议面；聊天与 Agent 只保存连接 ID，可以共用，也可以分别绑定。Claude Code backend 会把解析后的连接注入为 `ANTHROPIC_*`、`--model`、`--permission-mode`、`--allowedTools` 和 `--settings {"env": ...}`；Codex backend 会注入 `--model`、`OPENAI_*`、本次执行的 `-c model_providers.*`、`--sandbox` 和 `--ask-for-approval`。这些桥接细节不进入 UI。

聊天输入支持少量产品级 slash 命令：`/chat` 切回普通聊天，`/agent` 切到 Agent 模式，`/permission plan|edit` 切换第三方 CLI 权限模式，`/help` 查看命令。任务型快捷命令是 `/read`、`/write`、`/list`、`/delete`、`/move`，都进入同一个 `CompanionRuntime` 和授权文件夹边界；不提供面向用户的 shell 快捷入口。附件按钮会把用户选中的文件复制到授权文件夹的 `uploads/` 下，并把相对路径注入输入框，供本地工具或第三方 CLI 读取。

Agent 失败后的下一步建议由 `AgentTaskService` 统一生成，最终聊天回复和 Markdown 任务记忆共用同一套文案。第三方 CLI 的依赖缺失、配置缺失、权限等待、CLI 错误和中断会给出对应修复方向。

这条规则是产品边界，不是安全营销。它的目的很简单：用户平时得到的是普通聊天体验；需要 AI 做事时，用户能清楚知道 AI 可以动哪里、不能动哪里。

当前已建立项目自动化迭代检查入口：`CompanionRuntime.run_project_iteration_checks()`。默认检查包括工作区快照、Python 编译、Lite runtime 测试、Qt offscreen 桌面烟测、旧 Vision/embedding 运行时残留扫描、文档边界扫描，以及 PyInstaller 打包检查。检查过程固定通过内部 `local_tools` runtime 执行；这套内部 runtime 可以运行项目定义好的检查命令，但不会暴露给普通 Agent turn。结果会写入 Markdown 记忆，作为后续迭代上下文。

项目迭代检查固定走内部 `local_tools` runtime，不受用户当前选择的 `claude_code` / `codex_cli` 影响；第三方 CLI 只用于普通 Agent turn。

`npm run iterate` 是主入口：它会顺序生成检查报告、下一轮任务、当前 active task 和工作区稳定化报告。`next_task.json` 会记录 source report 路径、生成时间和 digest；`active_task.json` 和 `stabilization_report.json` 会继续记录上游 task/report digest。生成完成后会自动校验 `artifact_chain_ok`。`npm run continue` 只用于在已有 `next_task.json` 的基础上重新生成 active task 和稳定化报告；如果 `next_task.json` 落后于 `latest.json`、指向另一份 report，或 digest 对不上，它会拒绝继续，避免基于过期交接文件推进。

脚本不直接拼装 artifact 链；统一通过 `write_project_iteration_artifacts()` 写出并校验，避免 CLI 和 runtime/service 边界各维护一套流程。

命令行入口：

```powershell
powershell -ExecutionPolicy Bypass -File scripts\run_lite_iteration_checks.ps1
npm run iterate
powershell -ExecutionPolicy Bypass -File scripts\continue_lite_iteration.ps1
npm run continue
powershell -ExecutionPolicy Bypass -File scripts\iteration_status.ps1
npm run status
```

报告输出到：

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

报告包含：

- 每个检查的命令、退出码和受限输出；输出过长时会明确标记截断，避免把大日志灌进报告和记忆。
- `git status --short` 工作区快照。
- `diagnosis.failed_checks`。
- `diagnosis.dirty_paths`。
- `diagnosis.next_actions`，用于提示下一轮应优先修什么。
- `next_task.*`，用于把检查结果转成下一轮 Agent 可执行的修复/迭代任务。
- `active_task.*`，用于把下一轮任务归类为 `repair`、`stabilize_current_worktree` 或 `next_scope`。
- `stabilization_report.*`，用于在工作区已有变更时按架构边界分组，并写出 `stabilization_items` 逐组收口清单，避免在 dirty worktree 上继续扩大 scope。
- `artifact_chain.*` 和 `artifact_chain_ok`，用于证明 `latest -> next_task -> active_task -> stabilization_report` 这条交接链的路径和 digest 一致。
- `iteration_status.*`，用于保存 `npm run status` 的只读接手状态，摘要列出 `latest.*` 中每个检查的结果，并给出下一条 `next_stabilization_item`。

`npm run continue` 会读取 `next_task.json` 并生成当前 active task，同时刷新并打印和 `npm run status` 一致的接手摘要：

- `repair`：上一轮检查失败，先修复失败检查。
- `stabilize_current_worktree`：检查通过但工作区仍有未整理变更，先稳定当前改动。
- `next_scope`：检查通过且工作区干净，可以进入新的小范围实现任务。

当模式是 `stabilize_current_worktree` 时，`stabilization_report.md` 会把 dirty paths 分成 docs、config、companion_agent、desktop_ui、memory、providers、tests、scripts、packaging、project_meta、deleted_legacy 和 other，并为每组生成 status、path_count 和 focus。`next_stabilization_item` 按稳定化优先级选择，先处理 deleted_legacy 和 companion_agent，docs 靠后确认。这个报告不是发布文档，而是下一轮 Agent 工作交接：先确认已有改动都服务 Lite Agent 目标，再决定是否提交、继续修复或开启新 scope。

`npm run iterate` 和 `npm run continue` 结束时都会刷新 `iteration_status.*`。`npm run status` 是只读入口，不重新跑测试，不改写 `latest.*` 检查报告，只检查现有 artifact chain、active task 和 stabilization report，并刷新同一份 status 快照，用于快速判断当前是否可以接手、当前模式是什么、下一步该读哪份交接文件。它会摘要显示上次检查的名称、结果、skipped 状态和退出码，也会用最新检查证据自动验证可机器判断的 stabilization item，例如 deleted legacy 无残留引用。下一条 item 会带上 paths 和 `git diff -- ...` review command；完整检查输出仍以 `latest.*` 为准，`iteration_status.*` 只负责接手判断。

Agent 执行边界由配置控制：

```toml
[app]
data_dir = "./data"

[agent]
mode = "chat"
engine = "local_tools"
permission_mode = "plan"
workspace_root = "agent-workspace"
command_timeout_seconds = 120
cli_executable = ""

[memory]
path = "memory"

[providers]
stt_model_dir = "models/sense-voice"

[ai]
chat_connection_id = "builtin:pollinations"
agent_connection_id = ""
```

`data_dir` 的相对路径以应用根目录解析：开发运行时是项目根目录，打包后是可执行文件所在目录。`memory.path`、`agent.workspace_root` 和 `providers.stt_model_dir` 的相对路径再以解析后的 `data_dir` 为基准；只有显式绝对路径才会覆盖这套规则。因此上面的实际目录分别是 `./data/memory`、`./data/agent-workspace` 和 `./data/models/sense-voice`，不会随进程当前工作目录漂移。

`mode = "chat"` 表示普通聊天模式，也是默认值。切到 Agent 模式后，`workspace_root` 就是授权文件夹；Agent 只能修改这个文件夹里面的内容。`engine` 可选 `local_tools`、`claude_code`、`codex_cli`；持久化的 `permission_mode` 只允许 `plan`、`accept_edits`，不存在绕过审批和沙箱的模式。Codex 的 `accept_edits` 固定映射到 `workspace-write`；Claude Code 因无法在所有目标系统上证明进程级目录沙箱，当前强制使用只读 `plan`。`cli_executable` 最多只替换经过引擎校验的可执行文件路径；用户不能持久化任何额外 argv。Claude/Codex 的协议、模型、连接、工具、工作目录、沙箱和输出参数全部由 Lumina 根据类型化配置重建，其中 Codex 强制忽略用户级配置并只把授权文件夹作为进程工作根。聊天与 Agent 使用哪个模型连接由 `[ai]` 的两个连接 ID 决定。

设置页保存后通过同一个配置服务原子写盘，并立即更新当前 `CompanionRuntime`；聊天 provider、人物、语音、记忆和 Agent 设置都不需要重启。

## 人物形象

当前默认人物是夜希：

```text
lumina_lite/assets/characters/yexi/avatar.json
lumina_lite/assets/characters/yexi/idle/
```

用户可以在设置页 `Character` tab 切换人物，保存后立即生效。新增人物时，把人物目录放到：

```text
lumina_lite/assets/characters/<character_id>/
```

并提供 `avatar.json`。详细规则见 [docs/avatar-character-switching.md](docs/avatar-character-switching.md)。

## 启动

```powershell
powershell -ExecutionPolicy Bypass -File scripts\start_lite.ps1
```

兼容入口也已切到 Lite：

```powershell
.\start_lumina.ps1
.\start_lumina.bat
npm start
```

这些入口不再启动 PostgreSQL、FastAPI、Electron、Vite。

开发 smoke test：

```powershell
$env:QT_QPA_PLATFORM="offscreen"
$env:LUMINA_LITE_SMOKE_MS="300"
.\.venv-lite\Scripts\python.exe -m lumina_lite.main
```

## 测试

```powershell
python -m compileall -q lumina_lite
python -m pytest tests\test_lumina_lite_runtime.py -q
```

## 打包

```powershell
powershell -ExecutionPolicy Bypass -File scripts\build_lite.ps1
```

兼容构建入口也已切到 Lite：

```powershell
.\build_release.ps1
npm run build
```

输出：

```text
dist_lite/LuminaLite/LuminaLite.exe
```

打包产物 smoke test：

```powershell
$env:QT_QPA_PLATFORM="offscreen"
$env:LUMINA_LITE_SMOKE_MS="300"
.\dist_lite\LuminaLite\LuminaLite.exe
```

## 重构原则

- 一个 CompanionRuntime，不做两套聊天流程。
- 两个窗口共享同一套 runtime。
- Markdown 文件是长期记忆唯一真源。
- 不引入 embedding 或向量库；需要检索时优先使用结构化 Markdown、关键词、标签和最近上下文。
- 图片帧角色基座替代 Live2D 主链路。
- STT、TTS 是可选交互能力；关闭时文本聊天和 Agent 任务仍可用。
- Vision 不属于 Lite 主线，不作为待迁移能力保留。
- 迁移完成后删除旧架构，不保留兼容层。
