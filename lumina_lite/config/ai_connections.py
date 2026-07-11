from __future__ import annotations

from dataclasses import dataclass

from lumina_lite.config.models import AgentCliConfig, AiConnectionProfile, AiSection


@dataclass(frozen=True)
class AiConnectionTemplate:
    template_id: str
    name: str
    chat_endpoint: str = ""
    chat_model: str = ""
    claude_base_url: str = ""
    claude_model: str = ""
    claude_heavy_model: str = ""
    claude_balanced_model: str = ""
    claude_light_model: str = ""
    claude_subagent_model: str = ""
    claude_effort_level: str = ""
    codex_base_url: str = ""
    codex_model: str = ""
    auth_url: str = ""
    note: str = ""

    @property
    def connection_id(self) -> str:
        return f"builtin:{self.template_id}"

    def create_profile(self, *, profile_id: str, name: str | None = None) -> AiConnectionProfile:
        return AiConnectionProfile(
            profile_id=profile_id,
            name=(name or self.name).strip(),
            template_id=self.template_id,
            chat_endpoint=self.chat_endpoint,
            chat_model=self.chat_model,
            claude_base_url=self.claude_base_url,
            claude_model=self.claude_model,
            claude_heavy_model=self.claude_heavy_model,
            claude_balanced_model=self.claude_balanced_model,
            claude_light_model=self.claude_light_model,
            claude_subagent_model=self.claude_subagent_model,
            claude_effort_level=self.claude_effort_level,
            codex_base_url=self.codex_base_url,
            codex_model=self.codex_model,
        )


AI_CONNECTION_TEMPLATES: tuple[AiConnectionTemplate, ...] = (
    AiConnectionTemplate(
        template_id="pollinations",
        name="Pollinations",
        chat_endpoint="https://text.pollinations.ai/openai",
        chat_model="openai-fast",
        note="免 Key 的默认聊天连接。",
    ),
    AiConnectionTemplate(template_id="echo", name="Echo（本地测试）", note="只用于本地测试。"),
    AiConnectionTemplate(
        template_id="deepseek",
        name="DeepSeek",
        chat_endpoint="https://api.deepseek.com/chat/completions",
        chat_model="deepseek-v4-flash",
        claude_base_url="https://api.deepseek.com/anthropic",
        claude_model="deepseek-v4-flash",
        claude_heavy_model="deepseek-v4-pro",
        claude_balanced_model="deepseek-v4-flash",
        claude_light_model="deepseek-v4-flash",
        claude_subagent_model="deepseek-v4-flash",
        codex_base_url="https://api.deepseek.com",
        codex_model="deepseek-v4-flash",
        auth_url="https://platform.deepseek.com/api_keys",
    ),
    AiConnectionTemplate(
        template_id="anthropic",
        name="Anthropic",
        claude_base_url="https://api.anthropic.com",
        claude_model="claude-sonnet-4-6",
        claude_heavy_model="claude-opus-4-8",
        claude_balanced_model="claude-sonnet-4-6",
        claude_light_model="claude-haiku-4-5",
        claude_subagent_model="claude-haiku-4-5",
        auth_url="https://console.anthropic.com/keys",
    ),
    AiConnectionTemplate(
        template_id="openrouter",
        name="OpenRouter",
        chat_endpoint="https://openrouter.ai/api/v1/chat/completions",
        chat_model="deepseek/deepseek-chat",
        codex_base_url="https://openrouter.ai/api/v1",
        codex_model="openai/gpt-5.4",
        auth_url="https://openrouter.ai/keys",
    ),
    AiConnectionTemplate(
        template_id="siliconflow",
        name="SiliconFlow",
        chat_endpoint="https://api.siliconflow.cn/v1/chat/completions",
        chat_model="moonshotai/Kimi-K2-Instruct-0905",
        codex_base_url="https://api.siliconflow.cn/v1",
        codex_model="deepseek-ai/DeepSeek-V3",
        auth_url="https://cloud.siliconflow.cn/account/ak",
    ),
    AiConnectionTemplate(
        template_id="dashscope",
        name="Alibaba DashScope",
        claude_base_url="https://coding.dashscope.aliyuncs.com/apps/anthropic",
        claude_model="qwen3.6-plus",
        claude_heavy_model="qwen3.6-plus",
        claude_balanced_model="qwen3.6-plus",
        claude_light_model="qwen3.6-plus",
        claude_subagent_model="qwen3.6-plus",
        auth_url="https://bailian.console.aliyun.com/#/home",
    ),
    AiConnectionTemplate(
        template_id="volcano",
        name="Volcano Ark",
        claude_base_url="https://ark.cn-beijing.volces.com/api/coding",
        claude_model="doubao-seed-2.0-code",
        claude_heavy_model="doubao-seed-2.0-pro",
        claude_balanced_model="doubao-seed-2.0-code",
        claude_light_model="doubao-seed-2.0-lite",
        claude_subagent_model="doubao-seed-2.0-lite",
        auth_url="https://console.volcengine.com/ark/region:ark+cn-beijing/apiKey",
    ),
    AiConnectionTemplate(
        template_id="tencent",
        name="Tencent Hunyuan",
        claude_base_url="https://api.lkeap.cloud.tencent.com/coding/anthropic",
        claude_model="hunyuan-2.0-instruct-20251111",
        claude_heavy_model="hunyuan-2.0-instruct-20251111",
        claude_balanced_model="hunyuan-2.0-instruct-20251111",
        claude_light_model="hunyuan-2.0-instruct-20251111",
        claude_subagent_model="hunyuan-2.0-instruct-20251111",
        auth_url="https://console.cloud.tencent.com/lkeap/api",
    ),
    AiConnectionTemplate(
        template_id="moonshot",
        name="Kimi",
        chat_endpoint="https://api.moonshot.cn/v1/chat/completions",
        chat_model="kimi-k2.5",
        claude_base_url="https://api.moonshot.cn/anthropic",
        claude_model="kimi-k2.5",
        claude_heavy_model="kimi-k2.5",
        claude_balanced_model="kimi-k2.5",
        claude_light_model="kimi-k2.5",
        claude_subagent_model="kimi-k2.5",
        codex_base_url="https://api.moonshot.cn/v1",
        codex_model="kimi-k2.5",
        auth_url="https://platform.moonshot.cn/console/api-keys",
    ),
    AiConnectionTemplate(
        template_id="qianfan",
        name="Baidu Qianfan",
        claude_base_url="https://qianfan.baidubce.com/anthropic/coding",
        claude_model="qianfan-code-latest",
        claude_heavy_model="qianfan-code-latest",
        claude_balanced_model="qianfan-code-latest",
        claude_light_model="qianfan-code-latest",
        claude_subagent_model="qianfan-code-latest",
        auth_url="https://console.bce.baidu.com/qianfan/ais/console/applicationConsole/application",
    ),
    AiConnectionTemplate(template_id="custom", name="空白连接"),
)


def connection_templates() -> tuple[AiConnectionTemplate, ...]:
    return AI_CONNECTION_TEMPLATES


def get_connection_template(template_id: str) -> AiConnectionTemplate | None:
    normalized = str(template_id or "").strip().lower()
    return next((item for item in AI_CONNECTION_TEMPLATES if item.template_id == normalized), None)


def resolve_connection(ai: AiSection, connection_id: str) -> AiConnectionProfile | None:
    normalized = str(connection_id or "").strip()
    if normalized.startswith("builtin:"):
        template = get_connection_template(normalized.split(":", 1)[1])
        return template.create_profile(profile_id=template.connection_id) if template is not None else None
    return next((profile for profile in ai.profiles if profile.profile_id == normalized), None)


def available_connections(ai: AiSection) -> tuple[AiConnectionProfile, ...]:
    builtins = tuple(
        template.create_profile(profile_id=template.connection_id)
        for template in AI_CONNECTION_TEMPLATES
        if template.template_id != "custom"
    )
    return builtins + ai.profiles


def resolve_chat_connection(ai: AiSection) -> AiConnectionProfile | None:
    connection = resolve_connection(ai, ai.chat_connection_id)
    if connection is None or connection.template_id == "echo":
        return connection
    return connection if connection.chat_endpoint and connection.chat_model else None


def resolve_agent_cli_config(ai: AiSection, engine: str) -> AgentCliConfig:
    connection = resolve_connection(ai, ai.agent_connection_id)
    if connection is None:
        return AgentCliConfig()
    if engine == "claude_code":
        return AgentCliConfig(
            base_url=connection.claude_base_url,
            api_key=connection.api_key,
            model=connection.claude_model,
            heavy_model=connection.claude_heavy_model,
            balanced_model=connection.claude_balanced_model,
            light_model=connection.claude_light_model,
            subagent_model=connection.claude_subagent_model,
            effort_level=connection.claude_effort_level,
        )
    if engine == "codex_cli":
        return AgentCliConfig(
            base_url=connection.codex_base_url,
            api_key=connection.api_key,
            model=connection.codex_model,
        )
    return AgentCliConfig()


def connection_supports_agent(connection: AiConnectionProfile, engine: str) -> bool:
    if engine == "local_tools":
        return False
    if engine == "claude_code":
        return bool(connection.claude_base_url and connection.claude_model)
    if engine == "codex_cli":
        return bool(connection.codex_base_url and connection.codex_model)
    return False
