# Lumina Lite 可观测性与复盘边界

## 唯一追踪链

每次用户回合在执行前生成 `trace_id` 与 `turn_id`。同一回合内的上下文构建、LLM、Agent、权限、文件证据、记忆写入和 TTS 都继承该 Trace。语音识别拥有独立 Trace；由识别文本触发的回合通过 `parent_trace_id` 连接到 STT Trace。

Agent 任务在 Trace 下增加 `task_id`，LLM 调用继续使用 provider 的 `request_id`，权限问题使用 `question_id`，记忆整理使用 `batch_id`。这些 ID 不互相替代。

## 持久化证据

- `data/logs/lumina-lite.log*`：完整 LLM 请求/回复、Agent 协议、事件、堆栈和运行环境。单文件 25 MB，保留 12 份备份。
- `data/logs/lumina-crash.log`：Python fatal signal/all-thread 崩溃输出。
- `data/memory/history/*.jsonl`：包含 `session_id`、`trace_id`、`parent_trace_id` 和 `turn_id` 的对话真源。
- `data/memory/audit/memory_operations.jsonl`：记忆 create/update/archive/confirm 的不可变操作账本，保留 evidence、reason 和前后值。
- `data/audit/config_changes.jsonl`：配置 revision 与脱敏字段级 before/after。
- Agent 完成事件：创建、修改、删除文件及前后 SHA-256/大小。

## 诊断包

应用“运行日志”页的“导出诊断包”会生成 `data/diagnostics/lumina-diagnostic-*.zip`，包含：

- 当前脱敏配置及 revision；
- 应用、构建、Python、Qt、系统和 CLI 环境；
- 当前运行能力快照；
- 完整轮转日志和 crash log；
- 当前对话、记忆、curation 状态及记忆审计；
- 配置审计。

诊断包不会复制 Agent workspace 文件。API Key、Authorization、Token、Password 和常见 `sk-` 凭据会再次做文本级脱敏。
