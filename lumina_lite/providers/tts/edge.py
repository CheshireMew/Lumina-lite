from __future__ import annotations

import asyncio
import os
import tempfile
import threading
from pathlib import Path

from PySide6.QtCore import QEventLoop, QTimer, QUrl
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer

try:
    import edge_tts
except ModuleNotFoundError:  # pragma: no cover - optional runtime dependency.
    edge_tts = None  # type: ignore[assignment]


class EdgeTTSProvider:
    provider_id = "edge"

    def __init__(
        self,
        *,
        voice: str = "zh-CN-XiaoxiaoNeural",
        rate: str = "+0%",
        pitch: str = "+0Hz",
    ) -> None:
        self.voice = voice
        self.rate = rate
        self.pitch = pitch
        self._stop_event = threading.Event()

    @property
    def available(self) -> bool:
        return edge_tts is not None and os.name == "nt"

    @property
    def unavailable_reason(self) -> str:
        if edge_tts is None:
            return "缺少 Edge TTS 依赖：edge-tts"
        if os.name != "nt":
            return "Edge TTS playback is currently wired for Windows."
        return ""

    def speak(self, text: str, *, style: str = "natural") -> None:
        message = text.strip()
        if not message:
            return
        if not self.available:
            raise RuntimeError(self.unavailable_reason)

        self._stop_event.clear()
        with tempfile.TemporaryDirectory(prefix="lumina_edge_tts_") as tmp_dir:
            audio_path = Path(tmp_dir) / "speech.mp3"
            asyncio.run(self._write_audio(message, audio_path, style=style))
            if self._stop_event.is_set():
                return
            self._play_audio(audio_path, max_seconds=_playback_timeout_seconds(message))

    def stop(self) -> None:
        self._stop_event.set()

    async def _write_audio(self, text: str, audio_path: Path, *, style: str = "natural") -> None:
        rate, pitch = _voice_tuning_for_style(style, default_rate=self.rate, default_pitch=self.pitch)
        communicate = edge_tts.Communicate(
            text,
            self.voice,
            rate=rate,
            pitch=pitch,
        )
        await communicate.save(str(audio_path))

    def _play_audio(self, audio_path: Path, *, max_seconds: int) -> None:
        loop = QEventLoop()
        player = QMediaPlayer()
        audio_output = QAudioOutput()
        audio_output.setVolume(1.0)
        player.setAudioOutput(audio_output)
        player.setSource(QUrl.fromLocalFile(str(audio_path)))

        timeout = QTimer()
        timeout.setSingleShot(True)
        timeout.timeout.connect(loop.quit)
        stop_timer = QTimer()
        stop_timer.timeout.connect(lambda: loop.quit() if self._stop_event.is_set() else None)
        player.mediaStatusChanged.connect(
            lambda status: loop.quit()
            if status in {QMediaPlayer.EndOfMedia, QMediaPlayer.InvalidMedia}
            else None
        )
        player.errorOccurred.connect(lambda *_args: loop.quit())

        player.play()
        timeout.start(max_seconds * 1000)
        stop_timer.start(80)
        loop.exec()
        stop_timer.stop()
        player.stop()


def _playback_timeout_seconds(text: str) -> int:
    return max(10, min(180, round(len(text.strip()) / 3) + 10))


def _voice_tuning_for_style(
    style: str,
    *,
    default_rate: str = "+0%",
    default_pitch: str = "+0Hz",
) -> tuple[str, str]:
    value = style.strip().lower()
    if value == "soft":
        return "-8%", "-10Hz"
    if value == "bright":
        return "+8%", "+20Hz"
    if value == "quiet":
        return "-14%", "-20Hz"
    if value == "clear":
        return "+0%", "+0Hz"
    return default_rate or "+0%", default_pitch or "+0Hz"
