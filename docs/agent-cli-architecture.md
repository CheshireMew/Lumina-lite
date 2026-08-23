# Lumina Lite 统一 CLI 执行架构

## 产品边界

Lumina Lite 只有一个 `CompanionRuntime` 和一个聊天入口。陪伴模式与任务模式都由一次聊天模型调用生成结构化 `ConversationTurnEnvelope`；它同时包含场景理解、对话动作、来源声明、自然台词和可选的 `TaskBrief` / `TaskControl`。`route = task` 时，首次回复结束当前聊天回合，再由选定的 Agent 后端执行任务。用户可继续聊天，`route = task_control` 可查询、取消、追加要求或回答授权；每个异步任务结果再通过一次独立的 `runtime_event_turn` 生成角色回复。

Lumina CLI 与 Lumina Lite 是两个独立项目。Lumina CLI 是通用本地 Agent CLI；Lite 是桌面角色和交互外壳。Lite 固定绑定一个经过验证的 Lumina CLI 版本，但仍允许 Claude Code、Codex CLI、Grok Build 等作为并列后端。

用户只配置两个用途：

- `chat_profile_id`：聊天模型资料。
- `cli_id` + `auth_mode` + `execution_profile_id`：任务执行 CLI、模型来源和可选 API 资料。

Claude Code、Codex CLI、Grok Build、Lumina CLI 在产品层都是同一种对象，但兼容范围是注册表中的闭集。新增 CLI 必须先实现并测试自己的参数、权限、事件和取消适配器；项目不把任意可执行文件误报为兼容 CLI。

## 唯一真源

- CLI 注册表：`lumina_lite.config.cli_catalog.CLI_DEFINITIONS`。
- 服务商定义：`lumina_lite.config.ai_connections.PROVIDER_DEFINITIONS`。
- 用户 API 资料：`AppConfig.ai.profiles`。
- 聊天绑定：`AppConfig.ai.chat_profile_id`。
- 执行绑定：`AppConfig.agent.cli_id`、`AppConfig.agent.auth_mode`、`AppConfig.ai.execution_profile_id`。
- 授权文件夹与权限：`AppConfig.agent.workspace_root`、`permission_mode`。

Lumina CLI 后端的任务唯一真源是 CLI 后台服务的 SQLite 事件记录，Lite 的 `LuminaCliTaskManager` 只保存运行中的内存投影，不另写任务文件。其他外部 CLI 仍由 Lite 的 `AgentTaskStore` 持久化。同一个任务只有一个所有者，不会在两边各维护一份状态。

配置不保存任意 argv。正式版只加载随 Lite 发布并校验过版本的 Lumina CLI；开发模式只有显式设置 `LUMINA_CLI_DEV_ROOT` 才会使用独立源码目录。

## 配置结构

```toml
[agent]
mode = "chat"
cli_id = "lumina_cli"
auth_mode = "api"
workspace_root = "agent-workspace"
command_timeout_seconds = 120
permission_mode = "plan"

[ai]
chat_profile_id = "deepseek-main"
execution_profile_id = "deepseek-main"

[[ai.profiles]]
profile_id = "deepseek-main"
name = "DeepSeek"
provider_id = "deepseek"
api_key = ""
chat_endpoint = "https://api.deepseek.com/chat/completions"
chat_model = "deepseek-v4-flash"
openai_base_url = "https://api.deepseek.com"
anthropic_base_url = "https://api.deepseek.com/anthropic"
execution_api = "openai-completions"
execution_model = "deepseek-v4-pro"
```

`execution_api` 只允许 `openai-completions`、`openai-responses`、`anthropic-messages`。Lumina CLI 按这个字段创建本次任务专用的内存 provider；Codex API 模式只接受 `openai-responses`；Claude Code 使用 Anthropic Messages；Grok Build 的 API 模式只接受声明为 `openai-responses` 的 xAI 资料。这样连接是否兼容由协议事实决定，不再根据“有一个 OpenAI 风格地址”猜测。

`auth_mode = "account"` 时不读取执行 API 资料，由 Claude Code、Codex 或 Grok Build 使用自己的专用登录目录。Lumina CLI 的独立 TUI 可以维护自己的 Provider/OAuth 连接；Lite 只在当前连接中临时传递执行凭据，CLI 后台服务不得将其写入 SQLite。Lumina CLI 的 provider 定义通过无密钥参数进入原生 Agent，API Key 通过继承的匿名管道一次性传递；两者都不写入任务记录、命令行或配置文件。

## CLI 适配器

统一执行请求包含 `TaskBrief`、原始用户消息、经过预算裁剪的相关上下文、授权文件夹和权限模式。`TaskBrief` 是任务目标、完整说明、相关上下文、约束和预期产物的唯一交接结构；适配器负责：

1. 从注册表或固定 Lumina CLI 版本确定命令，不接受用户 argv。
2. 把服务商资料翻译为 CLI 的环境变量和参数。
3. 把输入编码成 CLI 原生格式。
4. 把 stdout、stderr、结果和权限问题归一成 Lumina 事件。
5. 在取消时终止完整进程树。

Claude Code 使用 `ANTHROPIC_*`、进程级 `--settings` 与 stream-json 控制协议；真实授权请求来自 `control_request/can_use_tool`，回执使用 `control_response`。Codex 使用 `OPENAI_API_KEY`、临时 model provider 和 `codex app-server --stdio` JSON-RPC；命令与文件授权分别接收 `item/commandExecution/requestApproval` 和 `item/fileChange/requestApproval`。两者都不修改用户全局配置。

Grok Build 使用官方 `grok agent stdio` ACP 接口。账号模式选择缓存登录，API 模式只在子进程注入 `XAI_API_KEY`；`session/request_permission` 在 Lumina 中按统一工作区策略检查并回执，`session/update` 的 `agent_message_chunk` 归一为输出事件。适配器不写入用户全局 Grok 配置，也不启用 `--always-approve`。

权限模式在配置中统一使用 `plan` / `accept_edits` / `auto`，但由注册表给出 CLI 专属文案，并由适配器转换成原生策略：

| CLI | `plan` | `accept_edits` | `auto` |
| --- | --- | --- | --- |
| Lumina CLI | AppContainer 只读工作区 | 先请求一次工作区写权限，批准后才启动可写 AppContainer | 使用已保存的工作区写权限启动，范围扩大仍暂停 |
| Claude Code | `plan`，只开放读取工具 | `manual`，Edit/Write/Bash 请求显示到 Lumina 授权界面 | `manual`，请求经边界检查后后台批准 |
| Codex CLI | app-server `read-only + never` | app-server `workspace-write + on-request` | app-server `workspace-write + never` |
| Grok Build | ACP Plan，修改请求拒绝 | ACP 真实请求经 Lumina 交互批准 | ACP 请求经边界检查后后台批准 |

所有适配器都以 `workspace_root` 为唯一工作目录，不接受用户自定义 `--add-dir`、`--cd`、额外沙箱或绕过权限参数。外部 CLI 继续由 Lite 的 `workspace_policy` 检查。Lumina CLI 还会在后台服务中规范化路径，并在 Windows 使用 AppContainer/LPAC 与 Job Object；取消时终止完整进程树。

## Lumina CLI 协议与任务真源

Lumina CLI 使用 `lumina.agent.v2` JSON-RPC。Windows 正式连接使用 `\\.\pipe\lumina-cli-v2`，嵌入和调试可使用 stdio。初始化必须同时精确匹配 `protocolVersion`、`runtimeId = "lumina-cli"` 和 `runtimeVersion = "0.2.0"`，避免旧 daemon 或同名进程被误连。公开接口包括：

- `task.create/get/list/steer/cancel/approve/acknowledge/subscribe`
- `job.create/update/pause/resume/delete`
- `workspace.grant/revoke`
- `capabilities.get`
- 项目工作记忆和扩展的审计接口

Agent 任务的唯一输入是协议顶层 `taskBrief`，权限意图是顶层 `executionPolicy`；metadata 只保留追踪标识，不再藏业务输入，也没有旧 prompt 回退。后台任务状态统一为 `queued / running / waiting_approval / waiting_client / blocked / canceling / failed / completed`。后台服务保存状态转换、权限、日志索引、调度、验证证据和产物。Agent 进程退出码为零仍不等于成功：后台必须解析到有效的最终 assistant 结果并生成 `agent_result` 证据；文件任务还必须由本次执行产生 `path_changed` 或其他明确验证证据，任务才能进入 `completed`。

Lite 使用稳定的 `task_id` 创建任务，并订阅同一条任务记录。Lite 断开后，依赖 Lite 临时凭据的任务进入 `waiting_client`；凭据不会落盘。相同 Lite 客户端重连并重新提供凭据后，后台服务继续原任务，而不是新建第二条记录。

任务详情使用一份版本化执行合同，不把外部 CLI 的内部推理冒充成计划。合同固定记录三段真实生命周期：确认目标与授权边界、调用选定 CLI、验证结果与工作区产物。Lite 本地任务把合同、任务上下文来源、验证回执和产物写进同一任务记录；Lumina CLI 任务则从 daemon 的 `taskBrief`、状态、`result.evidence` 和 `result.artifacts` 重建同一投影。`task.steer` 只修订 daemon 中原有任务，Lite 不创建第二条任务真源；不支持 steer 的一次性外部 CLI 明确报告不可原地修订。

Lite 只有在最终角色回复和会话记录成功写入后，才调用 `task.acknowledge`。因此 CLI 完成但 Lite 暂时关闭时，结果不会丢失；重连后仍可投递给用户。

## 扩展与工作记忆

Lumina CLI 原生扩展由独立版本的 `lumina.extension.v1` 管理。npm、Git 或本地来源先进入暂存状态，展示来源和能力；持久启用必须由用户确认。启用后的扩展由同一后台登记同时提供给 TUI 和后台 Agent。Pi 扩展兼容只存在于独立的 `@lumina-cli/pi-compat` 包，Lumina 核心不依赖它，也不跟随 Pi 核心更新。

Lite 只消费 `extension.list` 和 `extension.runtime` 做发现与核验：核对 manifest 版本、来源、声明能力、启用状态以及实际装载的 entry/skill/prompt/theme 数量。扩展的暂存、启用和禁用仍由 Lumina CLI 负责，Lite 不实现第二套扩展安装器。MCP 如果存在，也只是 `lumina.extension.v1` 下的一种可选能力，不进入 Lite runtime 核心。

项目工作记忆存放在 Lumina CLI 数据目录，并按工作区标识隔离。Markdown 是可读真源，SQLite FTS5 只做索引。自动记录只接受已经验证的命令、文件和检查结果；不生成用户画像、人物关系或角色记忆，也不使用 embedding 或向量库。

## UI

“神经链接”页面只展示：聊天模型、任务执行 CLI、模型来源、执行模型和服务商 API Key。内置预设隐藏协议地址；只有“自定义服务商”展开兼容端点。CLI 路径、环境变量、Claude 模型映射和 Codex provider 参数不向用户暴露。

Ollama 是免密聊天预设：Lite 通过 `/api/tags` 探测服务和发现模型，再把用户选择写入现有 OpenAI-compatible 聊天 profile，并继续使用同一条真实连接测试。Lite 不下载模型、不管理 Ollama 进程，也不建立第二套本地模型运行时。

首次运行诊断向导读取同一份运行配置并探测聊天资料、选定 CLI、账号登录状态、授权工作区、麦克风与 TTS 语音。完成状态持久化为 `app.setup_completed`，设置页可以随时重新运行。核心检查未通过时，最终操作明确显示为“稍后处理并关闭向导”；这只表示用户选择暂时关闭向导，未通过项目仍会持续显示在设置页，也不会被改写成成功状态。
