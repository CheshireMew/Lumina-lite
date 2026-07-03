from __future__ import annotations

import os
from copy import deepcopy
from pathlib import Path
from typing import Any

try:
    import tomllib
except ModuleNotFoundError:  # pragma: no cover - Python < 3.11 fallback.
    try:
        import tomli as tomllib  # type: ignore[no-redef]
    except ModuleNotFoundError:
        tomllib = None  # type: ignore[assignment]

from lumina_lite.config.defaults import DEFAULT_CONFIG
from lumina_lite.config.models import (
    AppConfig,
    AppSection,
    CompanionSection,
    DesktopSection,
    MemorySection,
    PackagingSection,
    ProvidersSection,
)


def load_config(path: str | Path | None = None) -> AppConfig:
    data = deepcopy(DEFAULT_CONFIG)
    config_path = Path(path) if path else Path("config/lumina-lite.toml")

    if config_path.exists():
        if tomllib is None:
            raise RuntimeError("TOML config loading requires Python 3.11 or newer.")
        with config_path.open("rb") as handle:
            user_data = tomllib.load(handle)
        _deep_update(data, user_data)

    return _build_config(data)


def _deep_update(target: dict[str, Any], source: dict[str, Any]) -> None:
    for key, value in source.items():
        if isinstance(value, dict) and isinstance(target.get(key), dict):
            _deep_update(target[key], value)
        else:
            target[key] = value


def _build_config(data: dict[str, Any]) -> AppConfig:
    app = data["app"]
    memory = data["memory"]
    return AppConfig(
        app=AppSection(
            name=str(app.get("name", "Lumina Lite")),
            language=str(app.get("language", "zh-CN")),
            data_dir=Path(app.get("data_dir", "./data")),
        ),
        desktop=DesktopSection(**data["desktop"]),
        companion=CompanionSection(**data["companion"]),
        memory=MemorySection(
            store=str(memory.get("store", "markdown")),
            path=Path(memory.get("path", "./data/memory")),
            recent_turn_limit=int(memory.get("recent_turn_limit", 20)),
            overflow_strategy=str(memory.get("overflow_strategy", "slide")),
            enable_embedding_index=bool(memory.get("enable_embedding_index", False)),
        ),
        providers=_build_providers(data["providers"]),
        packaging=PackagingSection(**data["packaging"]),
    )


def _build_providers(data: dict[str, Any]) -> ProvidersSection:
    provider_data = dict(data)
    env_api_key = os.environ.get("LUMINA_LITE_LLM_API_KEY")
    if env_api_key:
        provider_data["llm_api_key"] = env_api_key
    return ProvidersSection(
        llm=str(provider_data.get("llm", "pollinations")),
        llm_mode=str(provider_data.get("llm_mode", "free_tier")),
        llm_platform=str(provider_data.get("llm_platform", "pollinations")),
        llm_model=str(provider_data.get("llm_model", "openai-fast")),
        llm_base_url=str(provider_data.get("llm_base_url", "https://gen.pollinations.ai/v1")),
        llm_api_key=str(provider_data.get("llm_api_key", "")),
        llm_temperature=float(provider_data.get("llm_temperature", 0.7)),
        llm_top_p=float(provider_data.get("llm_top_p", 1.0)),
        llm_presence_penalty=float(provider_data.get("llm_presence_penalty", 0.0)),
        llm_frequency_penalty=float(provider_data.get("llm_frequency_penalty", 0.0)),
        llm_thinking_enabled=bool(provider_data.get("llm_thinking_enabled", False)),
        tts=str(provider_data.get("tts", "none")),
        stt=str(provider_data.get("stt", "none")),
        vision=str(provider_data.get("vision", "none")),
    )
