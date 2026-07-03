from __future__ import annotations

from typing import Any


DEFAULT_CONFIG: dict[str, Any] = {
    "app": {
        "name": "Lumina Lite",
        "language": "zh-CN",
        "data_dir": "./data",
    },
    "desktop": {
        "start_avatar_window": False,
        "start_control_window": True,
        "avatar_always_on_top": True,
    },
    "companion": {
        "character_id": "yexi",
        "user_id": "default_user",
        "user_name": "User",
    },
    "memory": {
        "store": "markdown",
        "path": "./data/memory",
        "recent_turn_limit": 20,
        "overflow_strategy": "slide",
        "enable_embedding_index": False,
    },
    "providers": {
        "llm": "pollinations",
        "llm_mode": "free_tier",
        "llm_platform": "pollinations",
        "llm_model": "openai-fast",
        "llm_base_url": "https://gen.pollinations.ai/v1",
        "llm_api_key": "",
        "llm_temperature": 0.7,
        "llm_top_p": 1.0,
        "llm_presence_penalty": 0.0,
        "llm_frequency_penalty": 0.0,
        "llm_thinking_enabled": False,
        "tts": "none",
        "stt": "none",
        "vision": "none",
    },
    "packaging": {
        "portable_mode": True,
    },
}
