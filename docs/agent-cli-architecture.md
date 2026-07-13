# Lumina Lite 统一 CLI 执行架构

## 产品边界

Lumina 只有一个 `CompanionRuntime` 和一个聊天入口。陪伴模式与任务模式都由一次聊天模型调用生成结构化 `ConversationTurnEnvelope`；它同时包含场景理解、对话动作、来源声明、自然台词和可选的 `TaskBrief` / `TaskControl`。`route = task` 时，首次回复结束当前聊天回合，`AgentTaskManager` 再让执行 CLI 在后台完成任务。用户可继续聊天，`route = task_control` 可查询、取消、排队追加或回答授权；每个异步任务结果再通过一次独立的 `runtime_event_turn` 生成角色回复。

后台任务以 `task_id` 为唯一关联键，状态统一为 `queued / running / waiting_permission / cancelling / finalizing / completed / failed / cancelled`。桌面任务卡只展示阶段、运行时长和是否等待授权，不展示模型推理或原始 CLI 噪声。当前只允许一个 CLI 任务实际运行，后续任务按队列顺序执行，避免同一授权工作区并发修改。

用户只配置两个用途：

- `chat_profile_id`：聊天模型资料。
- `cli_id` + `auth_mode` + `execution_profile_id`：任务执行 CLI、模型来源和可选 API 资料。

Claude Code、Codex CLI、Grok Build、Lumina Agent 和未来 CLI 在产品层都是同一种对象。实现层保留适配器，因为各 CLI 的参数、环境变量、权限和事件协议不同。

## 唯一真源

- CLI 注册表：`lumina_lite.config.cli_catalog.CLI_DEFINITIONS`。
- 服务商定义：`lumina_lite.config.ai_connections.PROVIDER_DEFINITIONS`。
- 用户 API 资料：`AppConfig.ai.profiles`。
- 聊天绑定：`AppConfig.ai.chat_profile_id`。
- 执行绑定：`AppConfig.agent.cli_id`、`AppConfig.agent.auth_mode`、`AppConfig.ai.execution_profile_id`。
- 授权文件夹与权限：`AppConfig.agent.workspace_root`、`permission_mode`。

配置不保存 CLI 路径和任意 argv。程序从注册表自动检测 PATH；没有安装时由 UI 展示安装入口。

## 配置结构

```toml
[agent]
mode = "chat"
cli_id = "lumina_agent"
auth_mode = "api"
workspace_root = "agent-workspace"
command_timeout_seconds = 120
permission_mode = "plan"

[ai]
chat_profile_id = "builtin:pollinations"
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
execution_model = "deepseek-v4-pro"
```

`auth_mode = "account"` 时不读取执行 API 资料，由 Claude Code、Codex 或 Grok Build 使用自己的当前登录状态。`auth_mode = "api"` 时，适配器根据自身协议选择 `openai_base_url` 或 `anthropic_base_url`；Grok Build 的 API 模式只接受 xAI 资料。

## CLI 适配器

统一执行请求包含 `TaskBrief`、原始用户消息、经过预算裁剪的相关上下文、授权文件夹和权限模式。`TaskBrief` 是任务目标、完整说明、相关上下文、约束和预期产物的唯一交接结构；适配器负责：

1. 从注册表确定命令，不接受用户 argv。
2. 把服务商资料翻译为 CLI 的环境变量和参数。
3. 把输入编码成 CLI 原生格式。
4. 把 stdout、stderr、结果和权限问题归一成 Lumina 事件。
5. 在取消时终止完整进程树。

Claude Code 使用 `ANTHROPIC_*`、进程级 `--settings` 与 stream-json 控制协议；真实授权请求来自 `control_request/can_use_tool`，回执使用 `control_response`。Codex 使用 `OPENAI_API_KEY`、临时 model provider 和 `codex app-server --stdio` JSON-RPC；命令与文件授权分别接收 `item/commandExecution/requestApproval` 和 `item/fileChange/requestApproval`。两者都不修改用户全局配置。

Grok Build 使用官方 `grok agent stdio` ACP 接口。账号模式选择缓存登录，API 模式只在子进程注入 `XAI_API_KEY`；`session/request_permission` 在 Lumina 中按统一工作区策略检查并回执，`session/update` 的 `agent_message_chunk` 归一为输出事件。适配器不写入用户全局 Grok 配置，也不启用 `--always-approve`。

权限模式在配置中统一使用 `plan` / `accept_edits` / `auto`，但由注册表给出 CLI 专属文案，并由适配器转换成原生策略：

| CLI | `plan` | `accept_edits` | `auto` |
| --- | --- | --- | --- |
| Lumina Agent | 变更前逐次询问 | 工作区内自动允许写入/移动/命令，删除仍询问 | 工作区内请求逐次经过边界检查后后台批准 |
| Claude Code | `plan`，只开放读取工具 | `manual`，Edit/Write/Bash 请求显示到 Lumina 授权界面 | `manual`，请求经边界检查后后台批准 |
| Codex CLI | app-server `read-only + never` | app-server `workspace-write + on-request` | app-server `workspace-write + never` |
| Grok Build | ACP Plan，修改请求拒绝 | ACP 真实请求经 Lumina 交互批准 | ACP 请求经边界检查后后台批准 |

所有适配器都以 `workspace_root` 为唯一工作目录，不接受用户自定义 `--add-dir`、`--cd`、额外沙箱或绕过权限参数。读取工具可以解析工作区外路径；创建、修改、移动、删除和命令工作目录只能位于工作区内。该规则由 `workspace_policy` 作为唯一策略源，在 CLI 授权回执前执行；交互档只允许“本次允许”，不会把 CLI 的长期授权缓存打开后绕过后续路径检查。

## Lumina Agent CLI

内置工具能力已经是独立子进程：开发环境运行 `python -m lumina_lite.agent_cli`，冻结后由主程序的 `--agent-cli` 模式启动。协议为 stdin/stdout JSONL。

自然任务由执行 API 的 function calling 循环规划；`/read`、`/write` 等输入也进入统一 `ConversationTurnEnvelope`，不再保留本地关键词或快捷动作路由。`ActionExecutor` 允许读取与列目录访问外部参考文件，但所有变更和命令仍受授权文件夹约束。写入、移动、删除和命令执行根据权限模式发出统一权限请求。

典型事件：

```json
{"type":"task","prompt":"整理项目","workspace":"D:/Project"}
{"type":"tool_started","tool":"list_dir","arguments":{"path":"."}}
{"type":"tool_finished","tool":"list_dir","ok":true,"output":"src/"}
{"type":"permission_request","text":"是否允许写入？","options":[{"label":"允许一次","value":"yes"}]}
{"type":"result","ok":true,"summary":"已完成整理。"}
```

## UI

“神经链接”页面只展示：聊天模型、任务执行 CLI、模型来源、执行模型和服务商 API Key。内置预设隐藏协议地址；只有“自定义服务商”展开兼容端点。CLI 路径、环境变量、Claude 模型映射和 Codex provider 参数不向用户暴露。

首次运行诊断向导读取同一份运行配置并探测聊天资料、选定 CLI、账号登录状态、授权工作区、麦克风与 TTS 语音。完成状态持久化为 `app.setup_completed`，设置页可以随时重新运行；完成向导不会把未通过项目伪装成成功。
