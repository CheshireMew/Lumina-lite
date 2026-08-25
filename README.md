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

## 下载、源码与许可

Windows 正式包统一发布在 [GitHub Releases](https://github.com/CheshireMew/Lumina-lite/releases)。如果页面中还没有带版本号的 ZIP 和对应 `.sha256` 文件，就表示项目尚未发布可供普通用户安装的正式版本；源码仓库里的开发启动和打包命令不等同于正式发布。

Lumina Lite 自有代码采用 GPL-3.0-or-later。夜希的人物设计、名称、视觉形象和动作帧不在 GPL 授权范围内，第三方库与随包运行时也分别遵循各自条款。下载、修改或再分发前请同时阅读 [LICENSE](LICENSE)、[LICENSING.md](LICENSING.md)、[ASSET-LICENSE.md](ASSET-LICENSE.md) 和 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。Windows 正式包还会按实际安装的依赖生成 `THIRD_PARTY_INVENTORY.json`，并在 `third-party-licenses/` 中附带对应许可文本。

## 当前状态

已落地的新基座：

- `lumina_lite/`：Python 原生应用基座。
- `CompanionRuntime`：伴侣行为唯一入口。
- `RoleHarness`：用户可见角色语言的唯一生成边界，统一处理身份、角色状态、事实证据、场景契约与输出门禁。设计真源见 [docs/role-harness.md](docs/role-harness.md)。
- `ConversationTurnEnvelope`：一次结构化调用同时返回路由、场景、事实来源、角色台词、affect 和可选任务说明。
- `RoleStateStore`：角色特质与关系数值的 Markdown 真源，与长期事实记忆分开。
- `TurnRepository`：只负责把完成回合写入 Markdown 历史。
- `AvatarWindow`：透明角色窗口基座。
- `avatar registry`：合并内置角色与 `data/avatars/` 用户角色包，支持逐动作预览、缺帧与回退报告、情绪动作映射和原子导入，不覆盖同名角色。
- `QmlControlWindow`：Qt Quick/QML 聊天控制台，设置、连接、记忆、历史与回合状态共用同一套主题和组件。
- `MarkdownMemoryStore`：Markdown 记忆真源。
- `ContinuityService`：用 `memory/continuity.md` 保存约定、提醒、纪念日、主动陪伴设置、投递状态、周回顾和关系时间线；主动联系默认关闭，并遵守免打扰时段与每日上限。
- `WorkspaceProfileService`：用 `data/workspace-profiles.md` 保存常用项目的 CLI、登录方式、权限、执行连接和背景说明，切换时仍只激活一个 Agent 授权目录。
- `DataPortabilityService`：创建带文件摘要的 ZIP 备份，恢复前展示差异并归档被覆盖的现有文件。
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
  desktop/      PySide6 桌面壳、Python/QML 桥接、Qt Quick 界面与托盘
  companion/    CompanionRuntime、RoleHarness、Agent 任务、事件与历史仓储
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

Lumina Lite 不内置默认云端聊天服务。首次启动时聊天连接为空，文本聊天会明确显示为尚未配置。请先在“神经链接”里新增 OpenAI 兼容连接、绑定为聊天连接并完成真实连接测试。密钥可以保存在该连接中；也可以用环境变量注入，但必须同时绑定准确的 `profile_id`，避免把一个服务商的密钥误发给另一个服务商：

```powershell
$env:LUMINA_LITE_LLM_PROFILE_ID="保存连接时生成的 profile_id"
$env:LUMINA_LITE_LLM_API_KEY="your_api_key_here"
```

配置文件可以从示例复制：

```powershell
Copy-Item config\lumina-lite.example.toml config\lumina-lite.toml
```

## 语音输出

默认使用 `edge`。这会调用 Edge TTS 在线合成，默认音色是 `zh-CN-XiaoxiaoNeural`，质量比 Windows SAPI 更自然，但需要网络。

Windows SAPI 仍可在设置里选择为 `sapi`，它不需要网络，但声音比较像系统朗读。

语音合成与播放由独立 TTS 队列处理，不阻塞 Qt 主线程，也不决定聊天回合是否已经完成。

## 语音输入

默认 STT provider 是 `sensevoice`。麦克风按钮会启动本机麦克风采集，VAD 检测到一句话结束后交给 SenseVoice 转写，转写文本会走同一个 `CompanionRuntime` 聊天入口。

首次使用前，设置向导或语音设置页会明确显示模型大小和准备状态；只有用户点击下载后才在后台准备模型，并显示进度。模型没有准备好时，麦克风入口会直接给出引导，不会用第一次录音偷偷触发大文件下载。模型与可续传的临时下载保存在：

```text
data/models/sense-voice/
```

依赖由 Lite 环境脚本安装，pip 缓存仍放在项目 `.pip-cache`：

```powershell
powershell -ExecutionPolicy Bypass -File scripts\setup_lite_env.ps1
```

如果麦克风不是系统默认设备，可以在设置页 `Voice` 里填写设备名；留空时使用系统默认麦克风。

## 同行、历史与桌面操作

左侧“同行”面板集中管理约定、提醒、纪念日、周回顾、关系时间线、工作区档案、主动陪伴设置以及备份恢复。聊天模型可以从用户的自然表达中提出一条待确认事项，只有确认后才启用提醒；启用后的事项可以稍后提醒、完成、归档或交给当前 Agent 模式执行。主动陪伴支持久别欢迎、间隔问候以及可单独开启的早晚问候，所有主动消息都遵守免打扰时段和每日上限。它们会进入同一条对话历史，也可以按设置显示 Windows 托盘通知或朗读；重启后会从持久化投递状态继续，不会重复展示已经完成的投递。

历史面板支持全文搜索，并可按日期范围、普通对话、记忆操作、Agent 任务和授权工作区组合筛选；结果可以回到对应的真实回合。工作区档案会显示各自最近的 Agent 任务。任务详情以工作台形式展示目标、当前阶段、步骤、结果摘要、错误、产物和验收检查，工作区内仍存在的产物可以直接打开或定位。

桌宠窗口会短暂显示角色回复气泡，双击打开控制台；右键可以直接回复、打开最近任务、回答当前 Agent 授权、切换语音输入或停止朗读。

Windows 全局快捷键默认启用，可在常规设置中关闭：

- `Ctrl+Alt+Space`：打开聊天控制台。
- `Ctrl+Alt+M`：切换语音输入。
- `Ctrl+Alt+S`：停止朗读。
- `Ctrl+Alt+A`：显示或隐藏桌宠。

角色设置页可以选择包含 `avatar.json` 的图片帧角色目录。程序会在导入前检查 manifest、图片边界、帧数与总体积，逐动作显示代表帧、帧率、循环方式、缺帧和回退状态，并允许把七种角色情绪映射到包内动作。程序只复制 manifest 实际引用的资源；导入完成后，情绪映射会随角色包保存并由运行时直接使用，角色也会出现在同一个形象列表中。

## Agent 能力

Lumina Lite 不是只负责闲聊的聊天窗口。当前和后续的能力重点都是 Agent 级任务执行：理解用户目标、拆解步骤、调用本地工具、读写项目文件、执行脚本、整理结果，并把稳定偏好和任务事实沉淀到 Markdown 记忆。

Agent 能力必须进入同一个 `CompanionRuntime`，不能新增第二套聊天入口。runtime 通过统一后端门面连接 `lumina_cli`、`claude_code`、`codex_cli` 和 `grok_build`；旧 Pi 后端不再注册，也不再出现在配置入口。详细边界见 [docs/agent-cli-architecture.md](docs/agent-cli-architecture.md)。

### 陪伴模式与任务模式

Lumina Lite 默认运行在陪伴模式。陪伴模式只负责对话、记忆和语音交互，不读写用户项目文件，不执行本地命令，也不尝试替用户修改文件。

任务模式必须由用户明确开启。开启后，用户仍然从同一个聊天入口输入需求。`RoleHarness` 的一次结构化调用返回 `ConversationTurnEnvelope`，同时区分普通聊天、澄清、本地任务和已有任务控制，并生成本轮唯一角色台词。只有 `route = task` 才创建新任务，`route = task_control` 负责查询进度、取消、原地修订 Lumina CLI 任务、排队追加任务或回答当前授权问题。

这个判断不依赖本地关键词路由。Envelope 内的 `TaskBrief` 包含目标、完整说明、相关上下文、约束和预期产物。回复显示并写入历史后，聊天回合立即结束，`AgentTaskManager` 在独立后台线程中把纯 `TaskBrief` 交给所选执行 CLI，因此长任务期间仍可继续聊天。CLI 完成后，真实结果以有界 Runtime facts 返回 `RoleHarness`，生成第二次异步角色回复。角色身份、性格和关系状态不会进入 CLI，CLI 计划和调试事件也不会插入聊天正文。

任务模式需要一个明确的授权文件夹。执行 CLI 只能修改这个文件夹里面的内容；写入、删除、移动、生成文件、运行会产生文件变化的命令，都必须限制在这个授权文件夹内。授权文件夹外的内容不能被修改。

所有执行 CLI 必须以授权文件夹作为工作目录，并通过 Lumina 的统一事件和结果格式回到对应 `task_id`。`lumina_cli` 通过 `lumina.agent.v2` JSON-RPC 把任务真源交给 Lumina CLI 后台服务；初始化会校验协议、运行时身份和 `0.2.0` 版本，Lite 只保存任务投影和界面状态。模型 provider 定义与 API Key 分开临时传入原生 Agent，凭据不进入 SQLite、配置文件或命令行。Lite 断开时需要凭据的任务进入 `waiting_client`，重连并再次提供凭据后继续。Claude Code 使用 stream-json 的 `control_request/control_response`，Codex 使用 `codex app-server --stdio` JSON-RPC，Grok Build 使用 ACP；这三个外部 CLI 仍由 Lite 本地任务服务持有。同一个任务只能有一个所有者。stdout JSON、stderr、文本增量和真实工具权限请求会先归一成 Lumina 事件；桌面 UI 或 `task_control/respond_permission` 收到用户选择后，会通过 `CompanionRuntime.answer_agent_permission()` 把答案写回对应后端协议。

Agent CLI 可用性通过 `CompanionRuntime.capability_snapshot()["agent"]` 暴露。程序按注册表自动检测路径；UI 不接受 CLI 路径或任意启动参数。未安装的外部 CLI 会显示安装入口。

模型服务商资料统一保存在 `[ai]`：内置定义提供协议端点、`execution_api` 和默认模型，用户资料只保存 API Key 与必要的模型覆盖。`execution_api` 明确区分 OpenAI Chat Completions、OpenAI Responses 和 Anthropic Messages；Codex API 模式只会显示 Responses 连接，Grok Build 只接受 xAI Responses 连接，Lumina CLI 则按连接声明的实际协议执行。聊天绑定和执行绑定分别引用 profile ID。执行绑定再选择 CLI 与 `account` / `api` 模型来源；各 CLI 适配器负责把同一份服务商资料翻译成自己的原生协议。

兼容范围只包括注册表中有完整适配器和测试的 Lumina CLI、Claude Code、Codex CLI、Grok Build。项目不会因为某个任意 CLI 能启动就宣称兼容；新增 CLI 必须实现任务输入、权限、事件、取消和结果验证的完整边界。

聊天输入支持少量产品级 slash 命令：`/chat` 切回陪伴模式，`/agent` 或 `/task` 切到任务模式，`/permission plan|edit|auto` 切换 CLI 权限模式，`/help` 查看命令。任务型快捷命令是 `/read`、`/write`、`/list`、`/delete`、`/move`，都进入同一个 `CompanionRuntime`。读取可以访问授权文件夹外的参考文件；创建、修改、移动、删除和命令执行只能留在授权文件夹内。

Agent 生命周期由 `AgentTaskManager` 统一管理，执行事实由唯一 `AgentRuntimeService` 返回，失败分类和下一步建议只基于真实结果生成；JSONL 对话历史会保留首次接单回复和异步完成回复。第三方 CLI 的依赖缺失、配置缺失和 CLI 错误会进入第二次自然回复；用户主动取消则由任务控制回复和任务状态卡确认，不再伪造完成回复。

任务卡可以打开完整详情：三阶段真实执行合同、当前阶段、授权工作区与权限策略、输入来源、验证回执和工作区产物都来自同一任务记录。Lumina CLI 扩展状态由 daemon 的 `extension.list` / `extension.runtime` 核验；Lite 不另建扩展安装器。聊天连接另提供 Ollama 免密预设，可探测本地服务并发现模型，随后仍走现有 OpenAI-compatible 连接测试；Lite 不负责下载或管理模型。

这条规则是产品边界，不是安全营销。它的目的很简单：用户平时得到的是普通聊天体验；需要 AI 做事时，用户能清楚知道 AI 可以动哪里、不能动哪里。

项目自动化迭代检查是独立开发脚本，不属于聊天运行时。`scripts/run_lite_iteration_checks.py` 直接创建 `ProjectIterationService`，执行工作区快照、Python 编译、Lite runtime 测试、Qt offscreen 桌面烟测和架构残留扫描，并生成可追溯报告。它不会进入 `CompanionRuntime`、伪装成聊天任务或写入伴侣记忆。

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
cli_id = "lumina_cli"
auth_mode = "api"
permission_mode = "plan"
workspace_root = "agent-workspace"
command_timeout_seconds = 120

[memory]
path = "memory"

[providers]
stt_model_dir = "models/sense-voice"

[ai]
chat_profile_id = ""
execution_profile_id = ""
```

`data_dir` 的相对路径以应用根目录解析：开发运行时是项目根目录，打包后是可执行文件所在目录。`memory.path`、`agent.workspace_root` 和 `providers.stt_model_dir` 的相对路径再以解析后的 `data_dir` 为基准；只有显式绝对路径才会覆盖这套规则。因此上面的实际目录分别是 `./data/memory`、`./data/agent-workspace` 和 `./data/models/sense-voice`，不会随进程当前工作目录漂移。

`mode = "chat"` 表示陪伴模式，也是默认值。切到任务模式后，`workspace_root` 就是授权文件夹。`cli_id` 来自 CLI 注册表；`auth_mode = "account"` 使用 CLI 当前登录账号，`api` 使用 `execution_profile_id` 指向的 API 资料。持久化的 `permission_mode` 只允许 `plan`、`accept_edits`、`auto`。CLI 路径、协议、环境变量、工具、工作目录、沙箱和输出参数全部由 Lumina 重建，不能由用户填写。

设置页保存后通过同一个配置服务原子写盘，并立即更新当前 `CompanionRuntime`；聊天 provider、人物、语音、记忆和 Agent 设置都不需要重启。

## 人物形象

当前默认人物是夜希：

```text
lumina_lite/assets/avatars/yexi/avatar.json
lumina_lite/assets/avatars/yexi/idle/
```

用户可以在设置页 `Character` tab 切换人物，保存后立即生效。新增人物时，把人物目录放到：

```text
lumina_lite/assets/avatars/<avatar_id>/
```

并提供 `avatar.json`。详细规则见 [docs/avatar-appearance-switching.md](docs/avatar-appearance-switching.md)。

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
.\.venv-lite\Scripts\python.exe -m lumina_lite.smoke
```

该入口会把配置和数据固定隔离到 `outputs/smoke/`，并关闭 STT、TTS 与 Agent
执行，避免开发检查读写用户配置或误触发外部服务。

## 测试

```powershell
.\.venv-lite\Scripts\python.exe -m compileall -q lumina_lite
powershell -ExecutionPolicy Bypass -File scripts\test_lite.ps1
```

仓库守卫会检查所有本地可达 Git 历史，而不只检查当前提交：单个 blob 不得超过
10 MiB，缓存、虚拟环境和构建输出不得进入历史；它还会检查当前树，阻止已经退役的
`automation/`、`example/`、`public/`、`python_backend/` 与
`voiceprint_profiles/` 重新成为活动入口。需要在推送前单独复查时：

```powershell
.\.venv-lite\Scripts\python.exe -m lumina_lite.tooling.repository_guard --all-history
.\.venv-lite\Scripts\python.exe -m lumina_lite.tooling.repository_guard
```

如果该命令报告旧历史违规，必须先审查并重写对应历史；不能通过放宽阈值或只检查
`HEAD` 来掩盖问题。

## 打包

打包只接受已经生成的 Lumina CLI `0.2.0` Windows 运行包。运行包目录必须直接包含
`lumina.exe`、`lumina-agent.exe`、`lumina-sandbox.ps1`、`LICENSE` 和
`THIRD_PARTY_NOTICES.md`，不再从开发源码目录或
系统 `PATH` 猜测运行时：

```powershell
$env:LUMINA_CLI_BUNDLE_ROOT="D:\path\to\lumina-cli-bundle"
powershell -ExecutionPolicy Bypass -File scripts\verify_lumina_cli_runtime.ps1
powershell -ExecutionPolicy Bypass -File scripts\build_lite.ps1
```

普通 push 和 pull request 只在 Windows 上运行 Python 3.10/3.12 质量检查、产品测试和桌面 smoke test，不生成可被误认作正式版本的安装包。公开发布由 `.github/workflows/release.yml` 独占：版本号只取自 `lumina_lite/__init__.py`，发布标签必须是同版本的 `vX.Y.Z`，目标提交必须已经进入 `main`。工作流随后读取固定的 Lumina CLI HTTPS 运行包和 SHA-256，完成下载校验、完整质量门禁、全量测试、正式打包与包内 smoke test，最后生成带版本号的 ZIP、SHA-256 文件和 GitHub Release。

推送版本标签时，仓库需要预先配置 `LUMINA_CLI_BUNDLE_URL` 与 `LUMINA_CLI_BUNDLE_SHA256` 两个 Actions 变量。需要在标签产生前演练或发布预览版时，也可以手动运行 Release 工作流并填写同样的 URL、SHA-256 和 prerelease 选项。两条入口进入同一个发布 job，不再由 CI 维护另一套打包实现。

兼容构建入口也已切到 Lite：

```powershell
.\build_release.ps1
npm run build
```

输出：

```text
dist_lite/LuminaLite/LuminaLite.exe
```

构建开始前会统一枚举 `archive/builds`、活动构建目录、PyInstaller 缓存和 `outputs/storage/build-runs`，分别记录逻辑长度、Windows 文件系统实际分配体积和按文件身份去重后的受管对象体积，再检查 4 GiB 预算、5 GiB 最低磁盘余量与最多三份历史构建。每次预检和成功、失败或中断终态都会写入运行清单；清理预览会区分候选归属体积与能够证明独占的可回收体积，未经授权只报告、不自动删除。构建脚本还会生成第三方许可清单、校验 Qt 运行时边界，并自动启动一次打包产物 smoke test。需要手动复查时：

```powershell
$env:LUMINA_LITE_CONFIG_PATH=(Resolve-Path .\build_lite\packaged-smoke\lumina-lite.toml)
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
