from __future__ import annotations

import asyncio
import logging
import os
import subprocess
from functools import lru_cache

try:
    import edge_tts
except ModuleNotFoundError:  # pragma: no cover - optional runtime dependency.
    edge_tts = None  # type: ignore[assignment]


VERIFIED_EDGE_TTS_VOICES: tuple[tuple[str, str], ...] = (
    ("晓晓 · 女声", "zh-CN-XiaoxiaoNeural"),
    ("晓伊 · 女声", "zh-CN-XiaoyiNeural"),
    ("云健 · 男声", "zh-CN-YunjianNeural"),
    ("云希 · 男声", "zh-CN-YunxiNeural"),
    ("云夏 · 男声", "zh-CN-YunxiaNeural"),
    ("云扬 · 男声", "zh-CN-YunyangNeural"),
)
EDGE_VOICE_LIST_TIMEOUT_SECONDS = 8.0
logger = logging.getLogger("lumina_lite.tts.voice_catalog")


def tts_voice_options(provider_id: str, *, configured_voice: str = "") -> list[dict[str, str]]:
    provider = provider_id.strip().lower()
    if provider == "edge":
        online_voice_ids = set(list_online_edge_voice_ids())
        options = [
            {"label": f"{label} · {voice_id}", "value": voice_id}
            for label, voice_id in VERIFIED_EDGE_TTS_VOICES
            if voice_id in online_voice_ids
        ]
    elif provider == "sapi":
        options = [{"label": "系统默认语音", "value": ""}]
        options.extend({"label": voice, "value": voice} for voice in list_sapi_voices())
    else:
        return []

    configured = configured_voice.strip()
    if provider == "sapi" and configured and all(option["value"] != configured for option in options):
        options.append({"label": f"{configured}（当前配置）", "value": configured})
    return options


@lru_cache(maxsize=1)
def list_online_edge_voice_ids() -> tuple[str, ...]:
    if edge_tts is None:
        return ()
    try:
        voices = asyncio.run(_load_online_edge_voice_ids())
    except Exception:  # The optional remote catalog must not break the settings view.
        logger.exception("EDGE TTS VOICE CATALOG LOAD FAILED")
        return ()
    return tuple(voices)


async def _load_online_edge_voice_ids() -> list[str]:
    if edge_tts is None:
        return []
    raw_voices = await asyncio.wait_for(
        edge_tts.list_voices(),
        timeout=EDGE_VOICE_LIST_TIMEOUT_SECONDS,
    )
    return [
        str(voice.get("ShortName") or "").strip()
        for voice in raw_voices
        if isinstance(voice, dict)
        and str(voice.get("Locale") or "") == "zh-CN"
        and str(voice.get("Status") or "GA") == "GA"
        and str(voice.get("ShortName") or "").strip()
    ]


def list_sapi_voices() -> list[str]:
    if os.name != "nt":
        return []
    script = (
        "[Console]::OutputEncoding = [Text.Encoding]::UTF8; "
        "$voice = New-Object -ComObject SAPI.SpVoice; "
        "$voices = $voice.GetVoices(); "
        "for ($i = 0; $i -lt $voices.Count; $i++) { $voices.Item($i).GetDescription() }"
    )
    try:
        result = subprocess.run(
            ["powershell", "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", script],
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
