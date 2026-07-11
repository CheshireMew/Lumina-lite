from __future__ import annotations

from typing import Any

DEFAULT_SYSTEM_PROMPT = (
    "你是当前启用的角色，一个本地优先、长期陪伴用户的 AI 虚拟伴侣。"
    "你有记忆，也有温度；默认用自然、简洁、直接但温柔的中文回应。"
    "普通聊天时不要把用户当成工单，不要声称已经执行本地操作；"
    "只有用户明确开启 Agent 模式并授权工作区后，才汇报实际执行结果。"
)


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
        "system_prompt": DEFAULT_SYSTEM_PROMPT,
    },
    "agent": {
        "mode": "chat",
        "engine": "local_tools",
        "workspace_root": "agent-workspace",
        "command_timeout_seconds": 120.0,
        "permission_mode": "plan",
        "cli_executable": "",
    },
    "ai": {
        "chat_connection_id": "builtin:pollinations",
        "agent_connection_id": "",
        "profiles": [],
    },
    "memory": {
        "path": "memory",
        "recent_turn_limit": 20,
        "overflow_strategy": "slide",
    },
    "audio": {
        "device_name": "",
        "sample_rate": 16000,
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
