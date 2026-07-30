from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass

from lumina_lite.subprocess_environment import run_external_process


@dataclass(frozen=True, slots=True)
class EdgeVoice:
    voice_id: str
    name_key: str
    gender: str
    locale: str


VERIFIED_EDGE_TTS_VOICES: tuple[EdgeVoice, ...] = (
    EdgeVoice("zh-CN-XiaoxiaoNeural", "xiaoxiao", "female", "zh-CN"),
    EdgeVoice("zh-CN-XiaoyiNeural", "xiaoyi", "female", "zh-CN"),
    EdgeVoice("zh-CN-YunjianNeural", "yunjian", "male", "zh-CN"),
    EdgeVoice("zh-CN-YunxiNeural", "yunxi", "male", "zh-CN"),
    EdgeVoice("zh-CN-YunxiaNeural", "yunxia", "male", "zh-CN"),
    EdgeVoice("zh-CN-YunyangNeural", "yunyang", "male", "zh-CN"),
    EdgeVoice("en-US-JennyNeural", "jenny", "female", "en-US"),
    EdgeVoice("en-US-AriaNeural", "aria", "female", "en-US"),
    EdgeVoice("en-US-GuyNeural", "guy", "male", "en-US"),
    EdgeVoice("en-US-DavisNeural", "davis", "male", "en-US"),
)
DEFAULT_EDGE_TTS_VOICES = {
    "zh-CN": "zh-CN-XiaoxiaoNeural",
    "en-US": "en-US-JennyNeural",
}


def default_edge_tts_voice(language: str) -> str:
    normalized = str(language or "").strip().lower().replace("_", "-")
    locale = "en-US" if normalized.startswith("en") else "zh-CN"
    return DEFAULT_EDGE_TTS_VOICES[locale]


def tts_voice_catalog(provider_id: str) -> list[dict[str, str]]:
    """Return provider voice metadata without desktop-language labels."""

    provider = provider_id.strip().lower()
    if provider == "edge":
        return [
            {
                "kind": "edge_voice",
                "name_key": voice.name_key,
                "gender": voice.gender,
                "locale": voice.locale,
                "value": voice.voice_id,
            }
            for voice in VERIFIED_EDGE_TTS_VOICES
        ]
    if provider == "sapi":
        return [
            {
                "kind": "system_default",
                "name_key": "",
                "gender": "",
                "locale": "",
                "value": "",
            },
            *[
                {
                    "kind": "installed_voice",
                    "name_key": voice,
                    "gender": "",
                    "locale": "",
                    "value": voice,
                }
                for voice in list_sapi_voices()
            ],
        ]
    return []


def list_sapi_voices() -> list[str]:
    if os.name != "nt":
        return []
    script = (
        "[Console]::OutputEncoding = [Text.Encoding]::UTF8; "
        "$voice = New-Object -ComObject SAPI.SpVoice; "
        "$voices = $voice.GetVoices(); "
        "for ($i = 0; $i -lt $voices.Count; $i++) { $voices.Item($i).GetDescription() }"
    )
    command = [
        "powershell",
        "-NoLogo",
        "-NoProfile",
        "-NonInteractive",
        "-Command",
        script,
    ]
    try:
        result = run_external_process(
            command,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=4,
            check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.SubprocessError):
        return []
    if result.returncode != 0:
        return []
    return list(dict.fromkeys(line.strip() for line in result.stdout.splitlines() if line.strip()))
