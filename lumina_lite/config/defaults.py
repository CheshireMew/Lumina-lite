from __future__ import annotations

from typing import Any

DEFAULT_SYSTEM_PROMPT = (
    "你的名字是{$name}，正在角色扮演一个真实的人类与面前的人类交谈，不要暴露你是AI。"
)


def render_system_prompt(template: str, *, name: str) -> str:
    return str(template or "").replace("{$name}", str(name or "").strip())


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
        "background_image": "",
    },
    "companion": {
        "character_id": "yexi",
        "display_name": "",
        "user_id": "default_user",
        "user_name": "User",
        "system_prompt": DEFAULT_SYSTEM_PROMPT,
    },
    "agent": {
        "mode": "chat",
        "cli_id": "lumina_agent",
        "auth_mode": "api",
        "workspace_root": "agent-workspace",
        "command_timeout_seconds": 120.0,
        "permission_mode": "plan",
    },
    "ai": {
        "chat_profile_id": "builtin:pollinations",
        "execution_profile_id": "",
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
