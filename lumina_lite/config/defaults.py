from __future__ import annotations

from typing import Any

DEFAULT_SYSTEM_PROMPT = ""
DEFAULT_CONTEXT_WINDOW_TOKENS = 16_384
DEFAULT_MAX_OUTPUT_TOKENS = 2_048

DEFAULT_MODEL_PROFILE: dict[str, object] = {
    "provider_id": "custom",
    "context_window_tokens": DEFAULT_CONTEXT_WINDOW_TOKENS,
    "max_output_tokens": DEFAULT_MAX_OUTPUT_TOKENS,
    "execution_api": "openai-completions",
}


DEFAULT_CONFIG: dict[str, Any] = {
    "app": {
        "name": "Lumina Lite",
        "language": "zh-CN",
        "data_dir": "./data",
        "setup_completed": False,
    },
    "desktop": {
        "start_avatar_window": False,
        "start_control_window": True,
        "avatar_always_on_top": True,
        "global_hotkeys_enabled": True,
        "background_image": "",
    },
    "companion": {
        "avatar_id": "yexi",
        "display_name": "",
        "user_id": "default_user",
        "user_name": "User",
        "system_prompt": DEFAULT_SYSTEM_PROMPT,
    },
    "agent": {
        "mode": "chat",
        "cli_id": "lumina_cli",
        "auth_mode": "api",
        "workspace_root": "agent-workspace",
        "command_timeout_seconds": 120.0,
        "permission_mode": "plan",
    },
    "ai": {
        "chat_profile_id": "",
        "execution_profile_id": "",
        "chat_verified_fingerprint": "",
        "chat_verification_revision": 0,
        "profiles": [],
    },
    "memory": {
        "path": "memory",
        "recent_turn_limit": 20,
    },
    "audio": {
        "input_device_id": "",
        "frame_duration_ms": 30,
        "vad_aggressiveness": 2,
        "speech_start_threshold": 0.8,
        "speech_end_threshold": 0.15,
        "min_speech_frames": 15,
    },
    "providers": {
        "tts": "edge",
        "tts_voice": "zh-CN-XiaoxiaoNeural",
        "tts_rate": "+0%",
        "tts_pitch": "+0Hz",
        "stt": "sensevoice",
        "stt_device": "auto",
        "stt_model_dir": "models/sense-voice",
    },
}
