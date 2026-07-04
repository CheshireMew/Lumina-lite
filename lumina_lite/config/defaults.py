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
        "background_image": "",
    },
    "companion": {
        "character_id": "yexi",
        "user_id": "default_user",
        "user_name": "User",
        "system_prompt": "你是 Lumina Lite，一个本地优先的 AI 伴侣。用自然、简洁的中文回复。",
    },
    "memory": {
        "store": "markdown",
        "path": "./data/memory",
        "recent_turn_limit": 20,
        "overflow_strategy": "slide",
        "enable_embedding_index": False,
    },
    "audio": {
        "device_name": "",
        "sample_rate": 16000,
        "frame_duration_ms": 30,
        "vad_aggressiveness": 3,
        "speech_start_threshold": 0.8,
        "speech_end_threshold": 0.15,
        "min_speech_frames": 15,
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
        "tts": "edge",
        "tts_voice": "zh-CN-XiaoxiaoNeural",
        "tts_rate": "+0%",
        "tts_pitch": "+0Hz",
        "stt": "sensevoice",
        "stt_device": "auto",
        "stt_model_dir": "./data/models/sense-voice",
        "vision": "none",
    },
    "packaging": {
        "portable_mode": True,
    },
}
