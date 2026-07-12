from __future__ import annotations

import asyncio
import os
import tempfile
import threading
from contextlib import suppress
from pathlib import Path

from PySide6.QtCore import QEventLoop, QTimer, QUrl
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer

from lumina_lite.config.voice_settings import combine_tts_adjustment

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

    def start(self) -> None:
        self._stop_event.clear()

    def speak(self, text: str, *, style: str = "natural") -> None:
        message = text.strip()
        if not message:
            return
        if not self.available:
            raise RuntimeError(self.unavailable_reason)
        if self._stop_event.is_set():
            return

        with tempfile.TemporaryDirectory(prefix="lumina_edge_tts_") as tmp_dir:
            audio_path = Path(tmp_dir) / "speech.mp3"
            asyncio.run(
                self._write_audio(
                    message,
                    audio_path,
                    style=style,
                    timeout_seconds=_synthesis_timeout_seconds(message),
                )
            )
            if self._stop_event.is_set():
                return
            self._play_audio(audio_path, max_seconds=_playback_timeout_seconds(message))

    def stop(self) -> None:
        self._stop_event.set()

    async def _write_audio(
        self,
        text: str,
        audio_path: Path,
        *,
        style: str = "natural",
        timeout_seconds: int,
    ) -> None:
        rate, pitch = _voice_tuning_for_style(style, default_rate=self.rate, default_pitch=self.pitch)
        communicate = edge_tts.Communicate(
            text,
            self.voice,
            rate=rate,
            pitch=pitch,
        )
        task = asyncio.create_task(communicate.save(str(audio_path)))
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout_seconds
        while not task.done():
            if self._stop_event.is_set():
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task
                return
            if loop.time() >= deadline:
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task
                raise TimeoutError(f"Edge TTS synthesis timed out after {timeout_seconds} seconds.")
            await asyncio.sleep(0.1)
        await task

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
            if status
            in {
                QMediaPlayer.MediaStatus.EndOfMedia,
                QMediaPlayer.MediaStatus.InvalidMedia,
            }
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


def _synthesis_timeout_seconds(text: str) -> int:
    return max(30, min(180, round(len(text.strip()) / 2) + 20))


def _voice_tuning_for_style(
    style: str,
    *,
    default_rate: str = "+0%",
    default_pitch: str = "+0Hz",
) -> tuple[str, str]:
    value = style.strip().lower()
    offsets = {
        "soft": (-8, -10),
        "bright": (8, 20),
        "quiet": (-14, -20),
        "clear": (0, 0),
    }
    rate_offset, pitch_offset = offsets.get(value, (0, 0))
    return (
        combine_tts_adjustment(default_rate or "+0%", rate_offset, "%"),
        combine_tts_adjustment(default_pitch or "+0Hz", pitch_offset, "Hz"),
    )
