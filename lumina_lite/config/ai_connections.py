from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from lumina_lite.config.defaults import (
    DEFAULT_CONTEXT_WINDOW_TOKENS,
    DEFAULT_MAX_OUTPUT_TOKENS,
    DEFAULT_MODEL_PROFILE,
)
from lumina_lite.config.models import AiSection, CliProviderConfig, ModelProviderProfile
from lumina_lite.config.schema import profile_token_budgets_valid

LLM_API_KEY_ENV = "LUMINA_LITE_LLM_API_KEY"
LLM_API_KEY_PROFILE_ENV = "LUMINA_LITE_LLM_PROFILE_ID"
EXECUTION_APIS = frozenset(
    {"openai-completions", "openai-responses", "anthropic-messages"}
)


@dataclass(frozen=True)
class ProviderDefinition:
    provider_id: str
    name: str
    chat_endpoint: str = ""
    chat_model: str = ""
    context_window_tokens: int = DEFAULT_CONTEXT_WINDOW_TOKENS
    max_output_tokens: int = DEFAULT_MAX_OUTPUT_TOKENS
    openai_base_url: str = ""
    anthropic_base_url: str = ""
    execution_api: str = str(DEFAULT_MODEL_PROFILE["execution_api"])
    execution_model: str = ""
    heavy_model: str = ""
    balanced_model: str = ""
    light_model: str = ""
    subagent_model: str = ""
    effort_level: str = ""
    auth_url: str = ""
    note: str = ""
    chat_streaming: bool = True
    chat_requires_api_key: bool = True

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
            execution_api=self.execution_api,
            execution_model=self.execution_model,
            heavy_model=self.heavy_model,
            balanced_model=self.balanced_model,
            light_model=self.light_model,
            subagent_model=self.subagent_model,
            effort_level=self.effort_level,
        )


@dataclass(frozen=True)
class ResolvedApiCredential:
    value: str = field(default="", repr=False)
    source: str = "none"


@dataclass(frozen=True)
class ResolvedChatConnection:
    profile_id: str
    provider_id: str = ""
    name: str = ""
    endpoint: str = ""
    model: str = ""
    api_key: str = field(default="", repr=False)
    credential_source: str = "none"
    streaming: bool = True
    context_window_tokens: int = DEFAULT_CONTEXT_WINDOW_TOKENS
    max_output_tokens: int = DEFAULT_MAX_OUTPUT_TOKENS
    available: bool = False
    reason: str = ""
    reason_code: str = ""


@dataclass(frozen=True)
class ResolvedCliConnection:
    cli_id: str
    auth_mode: str
    profile_id: str = ""
    provider_id: str = ""
    name: str = ""
    base_url: str = ""
    model: str = ""
    credential_source: str = "none"
    available: bool = False
    reason: str = ""
    reason_code: str = ""
    config: CliProviderConfig = field(
        default_factory=CliProviderConfig,
        repr=False,
    )


PROVIDER_DEFINITIONS: tuple[ProviderDefinition, ...] = (
    ProviderDefinition(
        provider_id="echo",
        name="Echo（本地测试）",
        note="只用于本地测试。",
        chat_requires_api_key=False,
    ),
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
        execution_api="anthropic-messages",
        execution_model="claude-sonnet-5",
        heavy_model="claude-opus-5",
        balanced_model="claude-sonnet-5",
        light_model="claude-haiku-4-5",
        subagent_model="claude-haiku-4-5",
        auth_url="https://console.anthropic.com/keys",
    ),
    ProviderDefinition(
        provider_id="openrouter",
        name="OpenRouter",
        chat_endpoint="https://openrouter.ai/api/v1/chat/completions",
        chat_model="deepseek/deepseek-v4-flash",
        openai_base_url="https://openrouter.ai/api/v1",
        execution_api="openai-responses",
        execution_model="openai/gpt-5.4",
        auth_url="https://openrouter.ai/keys",
    ),
    ProviderDefinition(
        provider_id="xai",
        name="xAI",
        chat_endpoint="https://api.x.ai/v1/chat/completions",
        chat_model="grok-4.5",
        openai_base_url="https://api.x.ai/v1",
        execution_api="openai-responses",
        execution_model="grok-4.5",
        auth_url="https://console.x.ai/",
    ),
    ProviderDefinition(
        provider_id="siliconflow",
        name="SiliconFlow",
        chat_endpoint="https://api.siliconflow.cn/v1/chat/completions",
        chat_model="deepseek-ai/DeepSeek-V3.2",
        openai_base_url="https://api.siliconflow.cn/v1",
        execution_model="deepseek-ai/DeepSeek-V3.2",
        auth_url="https://cloud.siliconflow.cn/account/ak",
    ),
    ProviderDefinition(
        provider_id="dashscope",
        name="Alibaba DashScope",
        anthropic_base_url="https://coding.dashscope.aliyuncs.com/apps/anthropic",
        execution_api="anthropic-messages",
        execution_model="qwen3.7-plus",
        heavy_model="qwen3.7-plus",
        balanced_model="qwen3.7-plus",
        light_model="qwen3.7-plus",
        subagent_model="qwen3.7-plus",
        auth_url="https://bailian.console.aliyun.com/#/home",
    ),
    ProviderDefinition(
        provider_id="volcano",
        name="Volcano Ark",
        anthropic_base_url="https://ark.cn-beijing.volces.com/api/coding",
        execution_api="anthropic-messages",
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
        execution_api="anthropic-messages",
        execution_model="tc-code-latest",
        heavy_model="tc-code-latest",
        balanced_model="tc-code-latest",
        light_model="tc-code-latest",
        subagent_model="tc-code-latest",
        auth_url="https://console.cloud.tencent.com/lkeap/api",
    ),
    ProviderDefinition(
        provider_id="moonshot",
        name="Kimi",
        chat_endpoint="https://api.moonshot.cn/v1/chat/completions",
        chat_model="kimi-k3",
        openai_base_url="https://api.moonshot.cn/v1",
        anthropic_base_url="https://api.moonshot.cn/anthropic",
        execution_model="kimi-k3",
        heavy_model="kimi-k3",
        balanced_model="kimi-k3",
        light_model="kimi-k3",
        subagent_model="kimi-k3",
        auth_url="https://platform.moonshot.cn/console/api-keys",
    ),
    ProviderDefinition(
        provider_id="qianfan",
        name="Baidu Qianfan",
        anthropic_base_url="https://qianfan.baidubce.com/anthropic/coding",
        execution_api="anthropic-messages",
        execution_model="qianfan-code-latest",
        heavy_model="qianfan-code-latest",
        balanced_model="qianfan-code-latest",
        light_model="qianfan-code-latest",
        subagent_model="qianfan-code-latest",
        auth_url="https://console.bce.baidu.com/qianfan/ais/console/applicationConsole/application",
    ),
    ProviderDefinition(
        provider_id="ollama",
        name="Ollama（本地）",
        chat_endpoint="http://127.0.0.1:11434/v1/chat/completions",
        chat_model="",
        note="复用 Ollama 的 OpenAI 兼容聊天接口；模型从本机服务发现。",
        chat_streaming=False,
        chat_requires_api_key=False,
    ),
    ProviderDefinition(
        provider_id="custom",
        name="自定义服务商",
        chat_requires_api_key=False,
    ),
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


def resolve_profile_api_credential(
    profile: ModelProviderProfile,
    *,
    environment: Mapping[str, str] | None = None,
) -> ResolvedApiCredential:
    configured = _clean_api_key(profile.api_key)
    if configured:
        return ResolvedApiCredential(value=configured, source="profile")
    values = os.environ if environment is None else environment
    bound_profile_id = str(values.get(LLM_API_KEY_PROFILE_ENV) or "").strip()
    if bound_profile_id != profile.profile_id:
        return ResolvedApiCredential()
    injected = _clean_api_key(values.get(LLM_API_KEY_ENV, ""))
    return (
        ResolvedApiCredential(value=injected, source="environment")
        if injected
        else ResolvedApiCredential()
    )


def resolve_chat_connection(
    ai: AiSection,
    profile_id: str | None = None,
    *,
    environment: Mapping[str, str] | None = None,
) -> ResolvedChatConnection:
    selected_id = str(
        ai.chat_profile_id if profile_id is None else profile_id
    ).strip()
    if not selected_id:
        return ResolvedChatConnection(
            profile_id="",
            reason="No chat connection is selected.",
            reason_code="not_configured",
        )
    profile = resolve_profile(ai, selected_id)
    if profile is None:
        return ResolvedChatConnection(
            profile_id=selected_id,
            reason="The selected chat connection is missing or incompatible.",
            reason_code="profile_not_found",
        )
    definition = get_provider_definition(profile.provider_id)
    credential = (
        ResolvedApiCredential()
        if profile.profile_id.startswith("builtin:")
        else resolve_profile_api_credential(profile, environment=environment)
    )
    if profile.provider_id == "echo":
        return _resolved_chat_connection(
            profile,
            credential=credential,
            available=True,
        )
    if not profile.chat_endpoint.strip():
        return _resolved_chat_connection(
            profile,
            credential=credential,
            reason="The selected chat connection has no chat endpoint.",
            reason_code="missing_endpoint",
        )
    if not valid_http_url(profile.chat_endpoint):
        return _resolved_chat_connection(
            profile,
            credential=credential,
            reason=(
                "The selected chat connection endpoint must be a complete HTTP "
                "or HTTPS URL."
            ),
            reason_code="invalid_endpoint",
        )
    if not profile.chat_model.strip():
        return _resolved_chat_connection(
            profile,
            credential=credential,
            reason="The selected chat connection has no chat model.",
            reason_code="missing_model",
        )
    if not _valid_token_budget(profile):
        return _resolved_chat_connection(
            profile,
            credential=credential,
            reason="The selected chat connection has an invalid token budget.",
            reason_code="invalid_token_budget",
        )
    if (
        definition is not None
        and definition.chat_requires_api_key
        and not credential.value
    ):
        return _resolved_chat_connection(
            profile,
            credential=credential,
            reason="The selected chat connection requires an API key.",
            reason_code="missing_api_key",
        )
    return _resolved_chat_connection(
        profile,
        credential=credential,
        available=True,
    )


def resolve_chat_profile(ai: AiSection) -> ModelProviderProfile | None:
    connection = resolve_chat_connection(ai)
    return resolve_profile(ai, connection.profile_id) if connection.available else None


def profile_uses_streaming(profile: ModelProviderProfile) -> bool:
    definition = get_provider_definition(profile.provider_id)
    return definition.chat_streaming if definition is not None else True


def resolve_cli_provider_config(
    ai: AiSection,
    cli_id: str,
    auth_mode: str,
    *,
    environment: Mapping[str, str] | None = None,
) -> CliProviderConfig:
    connection = resolve_cli_connection(
        ai,
        cli_id,
        auth_mode,
        environment=environment,
    )
    return connection.config if connection.available else CliProviderConfig()


def resolve_cli_connection(
    ai: AiSection,
    cli_id: str,
    auth_mode: str,
    *,
    environment: Mapping[str, str] | None = None,
) -> ResolvedCliConnection:
    from lumina_lite.config.cli_catalog import get_cli_definition

    selected_cli = str(cli_id or "").strip().lower()
    selected_auth = str(auth_mode or "").strip().lower()
    definition = get_cli_definition(selected_cli)
    if definition is None:
        return ResolvedCliConnection(
            cli_id=selected_cli,
            auth_mode=selected_auth,
            reason="The selected execution CLI is unknown.",
            reason_code="unknown_cli",
        )
    if selected_auth not in definition.auth_modes:
        return ResolvedCliConnection(
            cli_id=selected_cli,
            auth_mode=selected_auth,
            name=definition.name,
            reason="The selected execution CLI does not support this authentication mode.",
            reason_code="unsupported_auth_mode",
        )
    if selected_auth == "account":
        return ResolvedCliConnection(
            cli_id=selected_cli,
            auth_mode=selected_auth,
            name=definition.name,
            available=True,
        )

    selected_profile_id = str(ai.execution_profile_id or "").strip()
    profile = resolve_profile(ai, selected_profile_id)
    if profile is None:
        return ResolvedCliConnection(
            cli_id=selected_cli,
            auth_mode=selected_auth,
            profile_id=selected_profile_id,
            name=definition.name,
            reason="The selected execution connection is missing.",
            reason_code="profile_not_found",
        )
    credential = resolve_profile_api_credential(profile, environment=environment)
    config = _cli_provider_config(profile, selected_cli, credential)
    if selected_cli == "grok_build" and profile.provider_id != "xai":
        return _resolved_cli_connection(
            profile,
            cli_id=selected_cli,
            auth_mode=selected_auth,
            credential=credential,
            config=config,
            reason="Grok Build API mode requires an xAI execution connection.",
            reason_code="incompatible_profile",
        )
    if not config.base_url:
        return _resolved_cli_connection(
            profile,
            cli_id=selected_cli,
            auth_mode=selected_auth,
            credential=credential,
            config=config,
            reason="The selected execution connection has no API endpoint.",
            reason_code="missing_endpoint",
        )
    if not valid_http_url(config.base_url):
        return _resolved_cli_connection(
            profile,
            cli_id=selected_cli,
            auth_mode=selected_auth,
            credential=credential,
            config=config,
            reason=(
                "The selected execution connection endpoint must be a complete "
                "HTTP or HTTPS URL."
            ),
            reason_code="invalid_endpoint",
        )
    if not config.model:
        return _resolved_cli_connection(
            profile,
            cli_id=selected_cli,
            auth_mode=selected_auth,
            credential=credential,
            config=config,
            reason="The selected execution connection has no model.",
            reason_code="missing_model",
        )
    if not profile_supports_cli(profile, selected_cli):
        return _resolved_cli_connection(
            profile,
            cli_id=selected_cli,
            auth_mode=selected_auth,
            credential=credential,
            config=config,
            reason=(
                "The selected execution connection does not provide the API "
                "protocol required by this CLI."
            ),
            reason_code="incompatible_profile",
        )
    if not config.api_key:
        return _resolved_cli_connection(
            profile,
            cli_id=selected_cli,
            auth_mode=selected_auth,
            credential=credential,
            config=config,
            reason="The selected execution connection requires an API key.",
            reason_code="missing_api_key",
        )
    return _resolved_cli_connection(
        profile,
        cli_id=selected_cli,
        auth_mode=selected_auth,
        credential=credential,
        config=config,
        available=True,
    )


def profile_supports_cli(profile: ModelProviderProfile, cli_id: str) -> bool:
    if cli_id == "claude_code":
        return bool(
            valid_http_url(profile.anthropic_base_url)
            and profile.execution_model.strip()
        )
    if cli_id == "grok_build":
        return bool(
            profile.provider_id == "xai"
            and profile.execution_api == "openai-responses"
            and valid_http_url(profile.openai_base_url)
            and profile.execution_model.strip()
        )
    if cli_id == "codex_cli":
        return bool(
            profile.execution_api == "openai-responses"
            and valid_http_url(profile.openai_base_url)
            and profile.execution_model.strip()
        )
    if cli_id == "lumina_cli":
        base_url = (
            profile.anthropic_base_url
            if profile.execution_api == "anthropic-messages"
            else profile.openai_base_url
        )
        return bool(
            profile.execution_api in EXECUTION_APIS
            and valid_http_url(base_url)
            and profile.execution_model.strip()
        )
    return False


def _clean_api_key(value: object) -> str:
    normalized = str(value or "").strip()
    return "" if normalized.lower() in {"none", "null"} else normalized


def valid_http_url(value: object) -> bool:
    normalized = str(value or "").strip()
    try:
        parsed = urlsplit(normalized)
        port = parsed.port
    except ValueError:
        return False
    return (
        parsed.scheme.lower() in {"http", "https"}
        and bool(parsed.netloc)
        and parsed.hostname is not None
        and (port is None or 0 < port <= 65_535)
    )


def _cli_provider_config(
    profile: ModelProviderProfile,
    cli_id: str,
    credential: ResolvedApiCredential,
) -> CliProviderConfig:
    if cli_id == "claude_code":
        return CliProviderConfig(
            api="anthropic-messages",
            base_url=profile.anthropic_base_url.strip(),
            api_key=credential.value,
            model=profile.execution_model.strip(),
            heavy_model=profile.heavy_model.strip(),
            balanced_model=profile.balanced_model.strip(),
            light_model=profile.light_model.strip(),
            subagent_model=profile.subagent_model.strip(),
            effort_level=profile.effort_level.strip(),
        )
    if cli_id in {"codex_cli", "lumina_cli", "grok_build"}:
        base_url = (
            profile.anthropic_base_url
            if cli_id == "lumina_cli"
            and profile.execution_api == "anthropic-messages"
            else profile.openai_base_url
        )
        return CliProviderConfig(
            api=(
                profile.execution_api
                if cli_id == "lumina_cli"
                else "openai-responses"
            ),
            base_url=base_url.strip(),
            api_key=credential.value,
            model=profile.execution_model.strip(),
        )
    return CliProviderConfig()


def _resolved_cli_connection(
    profile: ModelProviderProfile,
    *,
    cli_id: str,
    auth_mode: str,
    credential: ResolvedApiCredential,
    config: CliProviderConfig,
    available: bool = False,
    reason: str = "",
    reason_code: str = "",
) -> ResolvedCliConnection:
    return ResolvedCliConnection(
        cli_id=cli_id,
        auth_mode=auth_mode,
        profile_id=profile.profile_id,
        provider_id=profile.provider_id,
        name=profile.name,
        base_url=config.base_url,
        model=config.model,
        credential_source=credential.source,
        available=available,
        reason=reason,
        reason_code=reason_code,
        config=config,
    )


def _resolved_chat_connection(
    profile: ModelProviderProfile,
    *,
    credential: ResolvedApiCredential,
    available: bool = False,
    reason: str = "",
    reason_code: str = "",
) -> ResolvedChatConnection:
    return ResolvedChatConnection(
        profile_id=profile.profile_id,
        provider_id=profile.provider_id,
        name=profile.name,
        endpoint=profile.chat_endpoint.strip(),
        model=profile.chat_model.strip(),
        api_key=credential.value,
        credential_source=credential.source,
        streaming=profile_uses_streaming(profile),
        context_window_tokens=profile.context_window_tokens,
        max_output_tokens=profile.max_output_tokens,
        available=available,
        reason=reason,
        reason_code=reason_code,
    )


def _valid_token_budget(profile: ModelProviderProfile) -> bool:
    return profile_token_budgets_valid(
        profile.context_window_tokens,
        profile.max_output_tokens,
    )
