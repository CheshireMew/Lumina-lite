from __future__ import annotations

from dataclasses import dataclass

from lumina_lite.config.models import AiSection, CliProviderConfig, ModelProviderProfile


@dataclass(frozen=True)
class ProviderDefinition:
    provider_id: str
    name: str
    chat_endpoint: str = ""
    chat_model: str = ""
    context_window_tokens: int = 16_384
    max_output_tokens: int = 2_048
    openai_base_url: str = ""
    anthropic_base_url: str = ""
    execution_model: str = ""
    heavy_model: str = ""
    balanced_model: str = ""
    light_model: str = ""
    subagent_model: str = ""
    effort_level: str = ""
    auth_url: str = ""
    note: str = ""
    chat_streaming: bool = True

    @property
    def profile_id(self) -> str:
        return f"builtin:{self.provider_id}"

    def create_profile(self, *, profile_id: str, name: str | None = None) -> ModelProviderProfile:
        return ModelProviderProfile(
            profile_id=profile_id,
            name=(name or self.name).strip(),
            provider_id=self.provider_id,
            chat_endpoint=self.chat_endpoint,
            chat_model=self.chat_model,
            context_window_tokens=self.context_window_tokens,
            max_output_tokens=self.max_output_tokens,
            openai_base_url=self.openai_base_url,
            anthropic_base_url=self.anthropic_base_url,
            execution_model=self.execution_model,
            heavy_model=self.heavy_model,
            balanced_model=self.balanced_model,
            light_model=self.light_model,
            subagent_model=self.subagent_model,
            effort_level=self.effort_level,
        )


PROVIDER_DEFINITIONS: tuple[ProviderDefinition, ...] = (
    ProviderDefinition(
        provider_id="pollinations",
        name="Pollinations",
        chat_endpoint="https://text.pollinations.ai/openai",
        chat_model="openai-fast",
        note="免费、匿名、无需 API Key；使用非流式响应以兼容匿名接口。",
        chat_streaming=False,
    ),
    ProviderDefinition(provider_id="echo", name="Echo（本地测试）", note="只用于本地测试。"),
    ProviderDefinition(
        provider_id="deepseek",
        name="DeepSeek",
        chat_endpoint="https://api.deepseek.com/chat/completions",
        chat_model="deepseek-v4-flash",
        openai_base_url="https://api.deepseek.com",
        anthropic_base_url="https://api.deepseek.com/anthropic",
        execution_model="deepseek-v4-pro",
        heavy_model="deepseek-v4-pro",
        balanced_model="deepseek-v4-flash",
        light_model="deepseek-v4-flash",
        subagent_model="deepseek-v4-flash",
        auth_url="https://platform.deepseek.com/api_keys",
    ),
    ProviderDefinition(
        provider_id="anthropic",
        name="Anthropic",
        anthropic_base_url="https://api.anthropic.com",
        execution_model="claude-sonnet-4-6",
        heavy_model="claude-opus-4-8",
        balanced_model="claude-sonnet-4-6",
        light_model="claude-haiku-4-5",
        subagent_model="claude-haiku-4-5",
        auth_url="https://console.anthropic.com/keys",
    ),
    ProviderDefinition(
        provider_id="openrouter",
        name="OpenRouter",
        chat_endpoint="https://openrouter.ai/api/v1/chat/completions",
        chat_model="deepseek/deepseek-chat",
        openai_base_url="https://openrouter.ai/api/v1",
        execution_model="openai/gpt-5.4",
        auth_url="https://openrouter.ai/keys",
    ),
    ProviderDefinition(
        provider_id="xai",
        name="xAI",
        chat_endpoint="https://api.x.ai/v1/chat/completions",
        chat_model="grok-4.5",
        openai_base_url="https://api.x.ai/v1",
        execution_model="grok-4.5",
        auth_url="https://console.x.ai/",
    ),
    ProviderDefinition(
        provider_id="siliconflow",
        name="SiliconFlow",
        chat_endpoint="https://api.siliconflow.cn/v1/chat/completions",
        chat_model="moonshotai/Kimi-K2-Instruct-0905",
        openai_base_url="https://api.siliconflow.cn/v1",
        execution_model="deepseek-ai/DeepSeek-V3",
        auth_url="https://cloud.siliconflow.cn/account/ak",
    ),
    ProviderDefinition(
        provider_id="dashscope",
        name="Alibaba DashScope",
        anthropic_base_url="https://coding.dashscope.aliyuncs.com/apps/anthropic",
        execution_model="qwen3.6-plus",
        heavy_model="qwen3.6-plus",
        balanced_model="qwen3.6-plus",
        light_model="qwen3.6-plus",
        subagent_model="qwen3.6-plus",
        auth_url="https://bailian.console.aliyun.com/#/home",
    ),
    ProviderDefinition(
        provider_id="volcano",
        name="Volcano Ark",
        anthropic_base_url="https://ark.cn-beijing.volces.com/api/coding",
        execution_model="doubao-seed-2.0-code",
        heavy_model="doubao-seed-2.0-pro",
        balanced_model="doubao-seed-2.0-code",
        light_model="doubao-seed-2.0-lite",
        subagent_model="doubao-seed-2.0-lite",
        auth_url="https://console.volcengine.com/ark/region:ark+cn-beijing/apiKey",
    ),
    ProviderDefinition(
        provider_id="tencent",
        name="Tencent Hunyuan",
        anthropic_base_url="https://api.lkeap.cloud.tencent.com/coding/anthropic",
        execution_model="hunyuan-2.0-instruct-20251111",
        heavy_model="hunyuan-2.0-instruct-20251111",
        balanced_model="hunyuan-2.0-instruct-20251111",
        light_model="hunyuan-2.0-instruct-20251111",
        subagent_model="hunyuan-2.0-instruct-20251111",
        auth_url="https://console.cloud.tencent.com/lkeap/api",
    ),
    ProviderDefinition(
        provider_id="moonshot",
        name="Kimi",
        chat_endpoint="https://api.moonshot.cn/v1/chat/completions",
        chat_model="kimi-k2.5",
        openai_base_url="https://api.moonshot.cn/v1",
        anthropic_base_url="https://api.moonshot.cn/anthropic",
        execution_model="kimi-k2.5",
        heavy_model="kimi-k2.5",
        balanced_model="kimi-k2.5",
        light_model="kimi-k2.5",
        subagent_model="kimi-k2.5",
        auth_url="https://platform.moonshot.cn/console/api-keys",
    ),
    ProviderDefinition(
        provider_id="qianfan",
        name="Baidu Qianfan",
        anthropic_base_url="https://qianfan.baidubce.com/anthropic/coding",
        execution_model="qianfan-code-latest",
        heavy_model="qianfan-code-latest",
        balanced_model="qianfan-code-latest",
        light_model="qianfan-code-latest",
        subagent_model="qianfan-code-latest",
        auth_url="https://console.bce.baidu.com/qianfan/ais/console/applicationConsole/application",
    ),
    ProviderDefinition(provider_id="custom", name="自定义服务商"),
)


def provider_definitions() -> tuple[ProviderDefinition, ...]:
    return PROVIDER_DEFINITIONS


def get_provider_definition(provider_id: str) -> ProviderDefinition | None:
    normalized = str(provider_id or "").strip().lower()
    return next((item for item in PROVIDER_DEFINITIONS if item.provider_id == normalized), None)


def resolve_profile(ai: AiSection, profile_id: str) -> ModelProviderProfile | None:
    normalized = str(profile_id or "").strip()
    if normalized.startswith("builtin:"):
        definition = get_provider_definition(normalized.split(":", 1)[1])
        return definition.create_profile(profile_id=definition.profile_id) if definition is not None else None
    return next((profile for profile in ai.profiles if profile.profile_id == normalized), None)


def available_profiles(ai: AiSection) -> tuple[ModelProviderProfile, ...]:
    builtins = tuple(
        definition.create_profile(profile_id=definition.profile_id)
        for definition in PROVIDER_DEFINITIONS
        if definition.provider_id != "custom"
    )
    return builtins + ai.profiles


def resolve_chat_profile(ai: AiSection) -> ModelProviderProfile | None:
    profile = resolve_profile(ai, ai.chat_profile_id)
    if profile is None or profile.provider_id == "echo":
        return profile
    return profile if profile.chat_endpoint and profile.chat_model else None


def profile_uses_streaming(profile: ModelProviderProfile) -> bool:
    definition = get_provider_definition(profile.provider_id)
    return definition.chat_streaming if definition is not None else True


def resolve_cli_provider_config(ai: AiSection, cli_id: str, auth_mode: str) -> CliProviderConfig:
    if auth_mode != "api":
        return CliProviderConfig()
    profile = resolve_profile(ai, ai.execution_profile_id)
    if profile is None:
        return CliProviderConfig()
    if cli_id == "claude_code":
        return CliProviderConfig(
            base_url=profile.anthropic_base_url,
            api_key=profile.api_key,
            model=profile.execution_model,
            heavy_model=profile.heavy_model,
            balanced_model=profile.balanced_model,
            light_model=profile.light_model,
            subagent_model=profile.subagent_model,
            effort_level=profile.effort_level,
        )
    if cli_id in {"codex_cli", "lumina_agent", "grok_build"}:
        return CliProviderConfig(
            base_url=profile.openai_base_url,
            api_key=profile.api_key,
            model=profile.execution_model,
        )
    return CliProviderConfig()


def profile_supports_cli(profile: ModelProviderProfile, cli_id: str) -> bool:
    if cli_id == "claude_code":
        return bool(profile.anthropic_base_url and profile.execution_model)
    if cli_id == "grok_build":
        return bool(
            profile.provider_id == "xai"
            and profile.openai_base_url
            and profile.execution_model
        )
    if cli_id in {"codex_cli", "lumina_agent"}:
        return bool(profile.openai_base_url and profile.execution_model)
    return False
