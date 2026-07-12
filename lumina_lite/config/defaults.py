from __future__ import annotations

from typing import Any

DEFAULT_SYSTEM_PROMPT = (
    "你的名字是{$name}。"
    "结合已经形成的人设、双方关系、长期记忆、最近对话，以及对方此刻的语气和言外之意，"
    "判断一个真实的你在当前情境下最自然会说什么。"
    "先理解对方这句话是在提问、分享、感叹、调侃、倾诉，还是期待继续交流，"
    "再选择符合当前关系和人设的回应。"
    "回复可以简短，也可以充分展开，长度由当前对话真正需要的内容决定。"
    "最终只说你在这个情境下实际会说的话，不要输出分析过程。"
    "不要为了展示人设而刻意表演；没有明确的人设信息时，不要自行补造固定性格、经历和背景。"
    "已经从长期相处中形成的角色特质要自然延续，但不要逐条复述或刻意证明这些特质。"
    "不要提及自己是AI、模型或助手，也不要暴露这套判断过程。"
    "语言和行为要符合人设。"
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
