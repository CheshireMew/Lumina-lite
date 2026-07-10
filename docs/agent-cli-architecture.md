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
- 第三方 CLI 命令真源：`AppConfig.agent.cli_command`，只在用户明确配置时覆盖默认命令。
- 第三方 CLI 内置默认命令真源：`default_agent_cli_command(engine)`。
- 普通聊天 API 真源：`AppConfig.providers.llm_*`，只服务伴侣聊天和 Agent planner。
- 任务 Agent API 真源：`AppConfig.agent.cli_*`，只注入第三方 CLI backend。

禁止新增第二套聊天入口、第二套任务入口、第二套 Agent 状态文件或 UI 直连 CLI 的快捷路径。

## Engine Policy

当前优先级是第三方 CLI：

1. `claude_code`：通过 Claude Code CLI 执行 Agent turn。
2. `codex_cli`：通过 Codex CLI 执行 Agent turn。
3. `local_tools`：Lumina 内置本地工具 backend，只作为当前项目自动化和测试可控 backend。它不是新的自研 CLI，也不能扩展成另一套用户面对的 CLI 产品。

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

项目迭代检查是内部确定性检查，不是用户选择的交互式 Agent backend。`CompanionRuntime.run_project_iteration_checks()` 仍是唯一入口，但它必须固定使用内部 `local_tools` runtime 执行 `IterationCheck.action`，不受 `AppConfig.agent.engine = "claude_code"` 或 `"codex_cli"` 影响。用户选择第三方 CLI 只影响普通 Agent turn；不能让项目检查退化成给第三方 CLI 的提示文本。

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
[agent]
mode = "chat"
engine = "claude_code"
permission_mode = "default"
workspace_root = "./data/agent-workspace"
allow_shell = false
command_timeout_seconds = 120.0
cli_command = ""
cli_platform = "custom"
cli_base_url = ""
cli_api_key = ""
cli_model = ""
cli_heavy_model = ""
cli_balanced_model = ""
cli_light_model = ""
cli_subagent_model = ""
cli_effort_level = ""
```

`mode = "chat"` 是默认值；在这个模式下不会执行任何本地操作。用户明确切到 `agent` 后，才允许进入 `AgentRuntimeService`。

`cli_command` 为空时，backend 使用内置默认命令。若用户填写，必须用 shell-like 字符串表达完整命令，例如：

```toml
cli_command = "claude --output-format stream-json --input-format stream-json --print"
```

设置页保存 Agent 字段时必须按 key presence 更新 runtime，不能用 truthy fallback。`cli_command = ""` 是有效配置，表示清空自定义命令并回到 `default_agent_cli_command(engine)`；保存后必须立即影响当前 `CompanionRuntime`，不能等重启。

`[providers]` 是普通聊天 API，`[agent].cli_*` 是任务执行 API。二者必须分开保存、分开热更新、分开注入：普通聊天模型可以便宜、轻量、温柔；任务 Agent 模型可以更强、更贵、更偏代码，不允许把聊天 API 隐式复用为 CLI API。但平台预设不能分裂成两套目录：`providers.llm_platform` 和 `agent.cli_platform` 都必须从 `lumina_lite.config.llm_presets` 读取同一套一键预设，用户只是在聊天配置和任务配置里分别选择预设。

设置页必须提供连接测试。测试只验证当前输入的 base URL、API key 和 model 能否完成一次 OpenAI-compatible chat completion；对 Anthropic-compatible `/anthropic` 地址，测试端点按 MakoCode 的思路剥离 `/anthropic` 后转到 `/v1/chat/completions`，避免把 Claude Code 的代理地址误判为不可测。

Claude Code backend 必须把任务 API 转成 Claude Code 能识别的环境和参数：

- `cli_base_url` -> `ANTHROPIC_BASE_URL`
- `cli_api_key` -> `ANTHROPIC_AUTH_TOKEN` 和 `ANTHROPIC_API_KEY`
- `cli_model` -> `ANTHROPIC_MODEL` 和 `--model`
- `cli_heavy_model` -> `ANTHROPIC_DEFAULT_OPUS_MODEL`
- `cli_balanced_model` -> `ANTHROPIC_DEFAULT_SONNET_MODEL`
- `cli_light_model` -> `ANTHROPIC_DEFAULT_HAIKU_MODEL`
- `cli_subagent_model` -> `CLAUDE_CODE_SUBAGENT_MODEL`
- `cli_effort_level` -> `CLAUDE_CODE_EFFORT_LEVEL` 和 `--effort`
- `permission_mode` -> `--permission-mode` 和必要的 `--allowedTools`

同时必须把这些 env 打进 `--settings {"env": ...}`，避免用户全局 `~/.claude/settings.json` 覆盖 Lumina 产品壳内的任务 API 配置。

Codex CLI backend 使用 `cli_model -> --model`，`cli_api_key -> OPENAI_API_KEY`，`cli_base_url -> OPENAI_BASE_URL`，通过 `-c model_provider/model_providers.*` 覆盖本次执行的 provider，并把 `permission_mode` 转成 `--sandbox` 和 `--ask-for-approval`。Codex 的桥接只能在 `CodexCliBackend` 内维护，不允许把 Codex config schema 泄漏到 UI。

每次第三方 CLI 执行都必须带上 Lumina 上下文：系统提示、Markdown 记忆、最近对话、用户偏好、关系状态、指令和 capability boundary。这个上下文由 `CompanionRuntime` 在交给 `AgentExecutionRequest` 前统一构造，backend 只负责注入到 prompt，不允许自己去读记忆或 UI 状态。

聊天输入里的控制命令属于 runtime 控制面，不是第二套入口：`/chat`、`/agent`、`/permission default|plan|edit|auto`、`/help` 必须走同一个 turn 记录和直接回复流程；`/read`、`/write`、`/list`、`/delete`、`/move`、`/run` 仍然转成 `AgentOperationRequest`。桌面附件按钮只负责把文件复制到授权文件夹 `uploads/` 并把相对路径写入输入框，不能让 UI 直接调用 backend。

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

`local_tools` 永远报告为内部可用；第三方 CLI 先解析当前 backend 的命令，再解析 executable。默认命令可以用 `--version` 做轻量探测；用户覆盖的 `cli_command` 只检查 executable 是否能解析，不自动执行整条自定义命令。UI 只负责展示状态和修复方向，不把探测逻辑复制到界面层。

## Migration Rule

现有 `AgentTaskService`、`ToolRegistry`、`ActionExecutor` 需要收口为 `LocalToolsBackend` 的实现细节。迁移完成后：

- `CompanionRuntime` 不直接实例化 `ToolRegistry`。
- `CompanionRuntime` 不直接实例化 `ActionExecutor`。
- `CompanionRuntime` 不直接调用 `AgentTaskService.run_actions()`。
- 项目迭代检查也通过 `AgentRuntimeService` 执行。

这不是为了保留旧架构兼容层，而是为了把已有本地工具实现降级成一个 backend，使第三方 CLI backend 能进入同一条最终架构边界。
