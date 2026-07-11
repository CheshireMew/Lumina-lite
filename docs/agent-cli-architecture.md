# Agent CLI Architecture

Lumina Lite 的 Agent 能力必须从一开始按最终形态设计：`CompanionRuntime` 是唯一用户入口和状态真源，第三方 CLI、自研 CLI、本地工具执行都只是 Agent 执行引擎。不能让 UI、LLM provider 或桌面窗口直接调用 Claude Code、Codex、本地 shell 或文件工具。

## Final Shape

```
ControlWindow / AvatarWindow / tray / voice
  -> CompanionRuntime
     -> TurnService
     -> AgentRuntimeService
        -> ClaudeCodeBackend
        -> CodexCliBackend
        -> LocalToolsBackend
```

`CompanionRuntime` 只判断当前 turn 是否进入 Agent 模式，并把任务交给 `AgentRuntimeService`。它不直接知道某个 CLI 的命令参数、流式协议、权限问答格式或工具列表。

## Single Sources

- 用户入口真源：`CompanionRuntime.submit_user_text()`。
- 长期记忆真源：Markdown memory store。
- Agent 模式真源：`AppConfig.agent.mode`。
- 授权文件夹真源：`AppConfig.agent.workspace_root`。
- Agent 执行引擎真源：`AppConfig.agent.engine`。
- 第三方 CLI 可执行文件真源：`AppConfig.agent.cli_executable`；只允许覆盖经引擎校验的可执行文件路径。
- 第三方 CLI 参数真源：`CLAUDE_CLI_ARGV_POLICY`、`CODEX_CLI_ARGV_POLICY` 与类型化 `AgentCliConfig`；配置文件不接受任意 argv。
- AI 连接真源：`AppConfig.ai.profiles`；内置模板只提供创建默认值，不保存用户数据。
- 用途绑定真源：`AppConfig.ai.chat_connection_id` 与 `AppConfig.ai.agent_connection_id`。

禁止新增第二套聊天入口、第二套任务入口、第二套 Agent 状态文件或 UI 直连 CLI 的快捷路径。

## Engine Policy

当前优先级是第三方 CLI：

1. `claude_code`：通过 Claude Code CLI 执行 Agent turn。
2. `codex_cli`：通过 Codex CLI 执行 Agent turn。
3. `local_tools`：Lumina 内置本地文件工具 backend。普通 Agent turn 只提供授权文件夹内的读写、列目录、移动和删除，不注册 shell 工具；项目自动化另用内部固定 runtime 执行预定义检查。它不是新的自研 CLI，也不能扩展成另一套用户面对的 CLI 产品。

未来如果恢复自研 CLI，必须作为新的 backend 接入 `AgentRuntimeService`，不能绕回 `CompanionRuntime` 或 UI。

## Boundary Rules

Agent backend 必须接收同一种 request，输出同一种 result：

- goal：用户目标的短描述。
- user_message：原始用户输入。
- actions：可选的结构化动作。`local_tools` 会执行这些动作；第三方 CLI 可以把它们作为提示上下文，也可以自行规划。
- workspace_root：授权文件夹。
- timeout：当前 turn 的执行时间上限。

无论 backend 是 Claude Code、Codex 还是本地工具，Lumina 都必须：

- 在进入 backend 前确认 `agent.mode = "agent"`。
- 将 backend 工作目录限制在 `workspace_root`。
- 把进度事件统一投射为 `agent_task_started`、`agent_task_plan_created`、`agent_step_started`、`agent_step_finished`、`agent_task_finished`。
- 把结果写回 Markdown 任务记忆。
- 将最终结果作为同一轮 assistant message 返回，不产生第二条对话流。

Planner 解析也按 backend 边界分流：`local_tools` 仍必须输出结构化 `actions`，否则不执行；`claude_code` / `codex_cli` 可以只输出 `goal`，`actions` 省略时视为空列表，并把原始 `user_message` 交给 CLI 自行规划。这个分流只能发生在 `CompanionRuntime` 到 `AgentRuntimeService` 的边界，不能让 UI 或 provider 自己判断。

项目迭代检查是内部确定性检查，不是用户选择的交互式 Agent backend。`CompanionRuntime.run_project_iteration_checks()` 仍是唯一入口，但它必须固定使用内部 `local_tools` runtime 执行 `IterationCheck.action`，不受 `AppConfig.agent.engine = "claude_code"` 或 `"codex_cli"` 影响。只有这个内部 runtime 固定注册 `run_command`；普通用户 runtime 始终关闭 shell 能力，而且配置模型不再包含 shell 开关。用户选择第三方 CLI 只影响普通 Agent turn；不能让项目检查退化成给第三方 CLI 的提示文本。

## Event Contract

UI 只消费 Lumina 事件，不消费 Claude Code/Codex 原始输出。统一事件包括：

- `agent_task_started`
- `agent_task_plan_created`
- `agent_step_started`
- `agent_step_finished`
- `agent_task_finished`
- `agent_decision_made`
- `assistant_message_delta`
- `assistant_message_finished`
- `agent_cli_json`
- `agent_cli_output_delta`
- `agent_cli_error_delta`
- `agent_cli_permission_required`

第三方 CLI 的 stdout/stderr、tool call、权限问题和错误都必须先归一化到这些事件，再进入桌面 UI。

`ClaudeCodeBackend` 和 `CodexCliBackend` 是两个具体 backend；它们可以复用同一个进程控制基类，但不能把默认命令、stdin 协议、JSON 解析规则混在一个 generic backend 里。新增 CLI 引擎时也必须新增具体 backend，而不是把 `CompanionRuntime` 或 UI 改成按引擎分支。

Claude Code backend 默认使用 stream-json 协议：

```text
claude --output-format stream-json --input-format stream-json --print
```

Lumina 通过 stdin 写入一行 `{ "type": "user", "message": ... }`，逐行解析 stdout JSON。`assistant.message.content[].text` 会归一成 `agent_cli_output_delta`，`result` 会进入最终 `ActionResult`，`tool_use` 或系统问题会归一成 `agent_cli_permission_required`。桌面 UI 只拿到 Lumina 归一化后的权限问题，用户选择会经 `CompanionRuntime.answer_agent_permission()` 回到 `AgentRuntimeService`，再按同一 stream-json 协议写回 CLI stdin。权限回答超时或 stdin 已关闭时，任务才会按失败处理。

用户中断当前 turn 时，`CompanionRuntime.interrupt()` 必须同时调用 `AgentRuntimeService.cancel()`。第三方 CLI backend 只能有一个活跃进程真源；取消时终止该进程、清理 pending permission queue，并把当前 Agent 结果标记为 `interrupted`。

Codex CLI backend 默认使用 plain stdin 协议：

```text
codex exec -
```

Lumina 将同一个 Agent prompt 写入 stdin 后关闭 stdin，让 Codex 自己完成规划与执行。Codex stdout 可以是普通文本，也可以是 JSON line；JSON line 中常见的 `agent_message` / `assistant_message` / `delta` / `output` 会归一成 `agent_cli_output_delta`，`task_complete` / `completed` / `result` / `done` 会进入最终 `ActionResult`。如果本机 Codex CLI 后续提供稳定的结构化协议，只允许在 `CodexCliBackend` 内迁移，不允许把协议判断泄漏到 UI 或 `CompanionRuntime`。

## Failure Guidance

Agent 失败后的用户回复和 Markdown 任务记忆必须共用同一套失败建议。`AgentTaskService` 是失败类型到下一步建议的唯一转换点：

- `dependency_missing`：第三方 CLI 时提示安装或修复对应 CLI。
- `config_missing`：第三方 CLI 时提示完成登录、API Key 或 CLI 配置。
- `permission_required`：提示在 Lumina 权限确认中继续，而不是让用户去猜 CLI stdin。
- `interrupted`：明确后台 CLI 进程已停止。
- `cli_error` / `command_failed`：提示查看对应 CLI 输出并修正后重试。

`CompanionRuntime` 的最终 assistant message 和 Markdown `agent_task` 记忆都必须调用这套建议，禁止在 UI、runtime 或 backend 内各写一份相似文案。

## Configuration

配置示例：

```toml
[app]
data_dir = "./data"

[agent]
mode = "chat"
engine = "claude_code"
permission_mode = "plan"
workspace_root = "agent-workspace"
command_timeout_seconds = 120.0
cli_executable = ""

[memory]
path = "memory"

[providers]
stt_model_dir = "models/sense-voice"

[ai]
chat_connection_id = "builtin:pollinations"
agent_connection_id = "my-agent"

[[ai.profiles]]
profile_id = "my-agent"
name = "My Agent"
template_id = "custom"
api_key = ""
chat_endpoint = ""
chat_model = ""
claude_base_url = "https://agent.example/anthropic"
claude_model = "agent-main"
claude_heavy_model = "agent-heavy"
claude_balanced_model = "agent-balanced"
claude_light_model = "agent-light"
claude_subagent_model = "agent-sub"
claude_effort_level = "high"
codex_base_url = "https://agent.example/v1"
codex_model = "agent-main"
```

`mode = "chat"` 是默认值；在这个模式下不会执行任何本地操作。用户明确切到 `agent` 后，才允许进入 `AgentRuntimeService`。

相对 `app.data_dir` 以应用根目录解析，不能依赖进程当前工作目录；相对的 `agent.workspace_root`、`memory.path` 和 `providers.stt_model_dir` 则统一以解析后的 `data_dir` 为基准。上述配置因此分别落到 `./data/agent-workspace`、`./data/memory` 和 `./data/models/sense-voice`。绝对路径保持为显式覆盖。

`permission_mode` 只有 `plan` 与 `accept_edits` 两个合法持久化值。未知值必须判为无效，不能恢复第三种模式或绕过分支。Codex 的 `accept_edits` 固定映射到 `workspace-write`；Claude Code 在缺少可证明的进程级目录沙箱时强制降为只读 `plan`。自定义 `cli_executable` 的 basename 必须与所选 Claude/Codex 引擎匹配。配置模型不再承载 argv，所以 `--cd`、`--add-dir`、任意 `-c`、外部 settings/MCP/plugin、任意输出路径和权限跳过参数都没有进入 backend 的持久化通道。

`cli_executable` 留空时使用 PATH 中的 `claude` 或 `codex`；需要指定安装位置时只填写可执行文件路径，例如：

```toml
cli_executable = "D:/Tools/Claude/claude.exe"
```

设置页保存 Agent 字段时通过统一配置 patch 更新 runtime。`cli_executable = ""` 表示回到引擎默认可执行文件；保存后立即影响当前 `CompanionRuntime`。Claude 固定使用安全模式、无会话持久化、只读工具白名单和 plan 权限。Codex 固定使用授权 workspace 作为 cwd，并注入 `--ignore-user-config`、`--ephemeral`、沙箱与审批策略；`--ask-for-approval` 位于 `exec` 子命令之前，符合 CLI 的实际参数层级。

连接管理只有一套真源：`AiConnectionTemplate` 是只读内置模板，`AiConnectionProfile` 是用户保存的可编辑连接，两个用途绑定只引用 profile ID。同一连接内部必须分别声明 `chat_endpoint`、`claude_base_url` 和 `codex_base_url`，不能再用单个 base URL 猜测协议。聊天和 Agent 可以绑定同一个 profile，也可以使用不同 profile。

神经链接负责模板复制、用户连接的新建/修改/另存为/删除和用途绑定。聊天连接测试必须直接请求 profile 保存的完整 `chat_endpoint`，禁止再根据 Claude/Codex 地址推导聊天地址。Agent 设置页只管理执行引擎、权限、命令和授权文件夹，不保存连接字段。

Claude Code backend 必须把 `AiConnectionProfile` 解析出的 `AgentCliConfig` 转成 Claude Code 能识别的环境和参数：

- `base_url` -> `ANTHROPIC_BASE_URL`
- `api_key` -> `ANTHROPIC_AUTH_TOKEN` 和 `ANTHROPIC_API_KEY`
- `model` -> `ANTHROPIC_MODEL` 和 `--model`
- `heavy_model` -> `ANTHROPIC_DEFAULT_OPUS_MODEL`
- `balanced_model` -> `ANTHROPIC_DEFAULT_SONNET_MODEL`
- `light_model` -> `ANTHROPIC_DEFAULT_HAIKU_MODEL`
- `subagent_model` -> `CLAUDE_CODE_SUBAGENT_MODEL`
- `effort_level` -> `CLAUDE_CODE_EFFORT_LEVEL` 和 `--effort`
- `permission_mode` -> `--permission-mode` 和必要的 `--allowedTools`

同时必须把这些 env 打进 `--settings {"env": ...}`，避免用户全局 `~/.claude/settings.json` 覆盖 Lumina 产品壳内的连接配置。

Codex CLI backend 使用解析后的 `model -> --model`、`api_key -> OPENAI_API_KEY`、`base_url -> OPENAI_BASE_URL`，通过 `-c model_provider/model_providers.*` 覆盖本次执行的 provider，并把 `permission_mode` 转成 `--sandbox` 和 `--ask-for-approval`。Codex 的桥接只能在 `CodexCliBackend` 内维护，不允许把 Codex config schema 泄漏到 UI。

每次第三方 CLI 执行都必须带上 Lumina 上下文：系统提示、Markdown 记忆、最近对话、用户偏好、关系状态、指令和 capability boundary。这个上下文由 `CompanionRuntime` 在交给 `AgentExecutionRequest` 前统一构造，backend 只负责注入到 prompt，不允许自己去读记忆或 UI 状态。

聊天输入里的控制命令属于 runtime 控制面，不是第二套入口：`/chat`、`/agent`、`/permission plan|edit`、`/help` 必须走同一个 turn 记录和直接回复流程；`/read`、`/write`、`/list`、`/delete`、`/move` 仍然转成 `AgentOperationRequest`。面向用户的控制面不提供命令执行快捷入口，也不能用文本命令重新打开 shell。桌面附件按钮只负责把文件复制到授权文件夹 `uploads/` 并把相对路径写入输入框，不能让 UI 直接调用 backend。

## Capability Status

Agent CLI 可用性也必须从 `CompanionRuntime.capability_snapshot()` 暴露，不能让设置页、托盘或窗口自己探测命令。`capability_snapshot()["agent"]` 至少包含：

- `engine`
- `available`
- `reason`
- `command`
- `command_source`
- `workspace_root`
- `executable`
- `resolved_path`

`local_tools` 永远报告为内部可用；第三方 CLI 解析最终固定命令中的 executable。默认 executable 可以用 `--version` 做轻量探测；用户覆盖的 `cli_executable` 只检查路径是否能解析，不执行 Agent 任务。UI 只负责展示状态和修复方向，不把探测逻辑复制到界面层。

## Migration Rule

现有 `AgentTaskService`、`ToolRegistry`、`ActionExecutor` 需要收口为 `LocalToolsBackend` 的实现细节。迁移完成后：

- `CompanionRuntime` 不直接实例化 `ToolRegistry`。
- `CompanionRuntime` 不直接实例化 `ActionExecutor`。
- `CompanionRuntime` 不直接调用 `AgentTaskService.run_actions()`。
- 项目迭代检查也通过 `AgentRuntimeService` 执行。

这不是为了保留旧架构兼容层，而是为了把已有本地工具实现降级成一个 backend，使第三方 CLI backend 能进入同一条最终架构边界。
