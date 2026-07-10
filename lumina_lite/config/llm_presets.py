from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class LlmProviderPreset:
    preset_id: str
    name: str
    base_url: str
    default_model: str
    heavy_model: str = ""
    balanced_model: str = ""
    light_model: str = ""
    subagent_model: str = ""
    auth_url: str = ""
    note: str = ""


LLM_PROVIDER_PRESETS: tuple[LlmProviderPreset, ...] = (
    LlmProviderPreset(
        preset_id="pollinations",
        name="Pollinations",
        base_url="https://gen.pollinations.ai/v1",
        default_model="openai-fast",
        note="免 key 聊天默认预设，不适合作为任务 Agent CLI 的稳定执行模型。",
    ),
    LlmProviderPreset(
        preset_id="deepseek",
        name="DeepSeek",
        base_url="https://api.deepseek.com/anthropic",
        default_model="deepseek-v4-flash",
        heavy_model="deepseek-v4-pro",
        balanced_model="deepseek-v4-flash",
        light_model="deepseek-v4-flash",
        subagent_model="deepseek-v4-flash",
        auth_url="https://platform.deepseek.com/api_keys",
        note="Anthropic 兼容端点，适合 Claude Code 任务 API。",
    ),
    LlmProviderPreset(
        preset_id="anthropic",
        name="Anthropic",
        base_url="https://api.anthropic.com",
        default_model="claude-sonnet-4-6",
        heavy_model="claude-opus-4-8",
        balanced_model="claude-sonnet-4-6",
        light_model="claude-haiku-4-5",
        subagent_model="claude-haiku-4-5",
        auth_url="https://console.anthropic.com/keys",
        note="Claude 官方 API。",
    ),
    LlmProviderPreset(
        preset_id="openrouter",
        name="OpenRouter",
        base_url="https://openrouter.ai/api",
        default_model="deepseek/deepseek-chat",
        heavy_model="anthropic/claude-sonnet-4-6",
        balanced_model="deepseek/deepseek-chat",
        light_model="google/gemini-2.5-flash",
        subagent_model="google/gemini-2.5-flash",
        auth_url="https://openrouter.ai/keys",
        note="多模型聚合，Base URL 不加 /v1。",
    ),
    LlmProviderPreset(
        preset_id="siliconflow",
        name="SiliconFlow",
        base_url="https://api.siliconflow.cn/",
        default_model="moonshotai/Kimi-K2-Instruct-0905",
        heavy_model="deepseek-ai/DeepSeek-R1",
        balanced_model="deepseek-ai/DeepSeek-V3",
        light_model="Qwen/Qwen2.5-7B-Instruct",
        subagent_model="Qwen/Qwen2.5-7B-Instruct",
        auth_url="https://cloud.siliconflow.cn/account/ak",
        note="国产模型聚合。",
    ),
    LlmProviderPreset(
        preset_id="dashscope",
        name="Alibaba DashScope",
        base_url="https://coding.dashscope.aliyuncs.com/apps/anthropic",
        default_model="qwen3.6-plus",
        heavy_model="qwen3.6-plus",
        balanced_model="qwen3.6-plus",
        light_model="qwen3.6-plus",
        subagent_model="qwen3.6-plus",
        auth_url="https://bailian.console.aliyun.com/#/home",
        note="百炼 Coding Plan 端点。",
    ),
    LlmProviderPreset(
        preset_id="volcano",
        name="Volcano Ark",
        base_url="https://ark.cn-beijing.volces.com/api/coding",
        default_model="doubao-seed-2.0-code",
        heavy_model="doubao-seed-2.0-pro",
        balanced_model="doubao-seed-2.0-code",
        light_model="doubao-seed-2.0-lite",
        subagent_model="doubao-seed-2.0-lite",
        auth_url="https://console.volcengine.com/ark/region:ark+cn-beijing/apiKey",
        note="火山方舟 Coding 端点。",
    ),
    LlmProviderPreset(
        preset_id="tencent",
        name="Tencent Hunyuan",
        base_url="https://api.lkeap.cloud.tencent.com/coding/anthropic",
        default_model="hunyuan-2.0-instruct-20251111",
        heavy_model="hunyuan-2.0-instruct-20251111",
        balanced_model="hunyuan-2.0-instruct-20251111",
        light_model="hunyuan-2.0-instruct-20251111",
        subagent_model="hunyuan-2.0-instruct-20251111",
        auth_url="https://console.cloud.tencent.com/lkeap/api",
        note="腾讯混元 Coding 端点。",
    ),
    LlmProviderPreset(
        preset_id="moonshot",
        name="Kimi",
        base_url="https://api.moonshot.cn/anthropic",
        default_model="kimi-k2.5",
        heavy_model="kimi-k2.5",
        balanced_model="kimi-k2.5",
        light_model="kimi-k2.5",
        subagent_model="kimi-k2.5",
        auth_url="https://platform.moonshot.cn/console/api-keys",
        note="Kimi Anthropic 兼容端点。",
    ),
    LlmProviderPreset(
        preset_id="qianfan",
        name="Baidu Qianfan",
        base_url="https://qianfan.baidubce.com/anthropic/coding",
        default_model="qianfan-code-latest",
        heavy_model="qianfan-code-latest",
        balanced_model="qianfan-code-latest",
        light_model="qianfan-code-latest",
        subagent_model="qianfan-code-latest",
        auth_url="https://console.bce.baidu.com/qianfan/ais/console/applicationConsole/application",
        note="千帆 Coding 端点。",
    ),
    LlmProviderPreset(
        preset_id="custom",
        name="Custom",
        base_url="",
        default_model="",
    ),
)


def provider_preset_ids() -> list[str]:
    return [preset.preset_id for preset in LLM_PROVIDER_PRESETS]


def get_provider_preset(preset_id: str) -> LlmProviderPreset | None:
    normalized = str(preset_id or "").strip().lower()
    return next((preset for preset in LLM_PROVIDER_PRESETS if preset.preset_id == normalized), None)

