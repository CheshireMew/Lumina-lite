from __future__ import annotations

import asyncio
import os
import shutil
import tempfile
import threading
from contextlib import suppress
from pathlib import Path

from PySide6.QtCore import QEventLoop, QTimer, QUrl
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer

from lumina_lite.config.voice_settings import combine_tts_adjustment

MAX_EDGE_AUDIO_BYTES = 64 * 1024 * 1024
MIN_EDGE_TEMP_FREE_BYTES = 128 * 1024 * 1024

try:
    import edge_tts
except ModuleNotFoundError:  # pragma: no cover - optional runtime dependency.
    edge_tts = None  # type: ignore[assignment]


class EdgeTTSPlaybackError(RuntimeError):
    def __init__(self, reason_code: str, detail: str) -> None:
        super().__init__(detail)
        self.reason_code = reason_code


class EdgeTTSProvider:
    provider_id = "edge"

    def __init__(
        self,
        *,
        voice: str = "zh-CN-XiaoxiaoNeural",
        rate: str = "+0%",
        pitch: str = "+0Hz",
        temp_root: str | Path | None = None,
    ) -> None:
        self.voice = voice
        self.rate = rate
        self.pitch = pitch
        self._temp_root = Path(temp_root) if temp_root is not None else None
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

        temporary_parent = self._prepare_temp_root()
        with tempfile.TemporaryDirectory(
            prefix="lumina_edge_tts_",
            dir=temporary_parent,
        ) as tmp_dir:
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

    def _prepare_temp_root(self) -> str | None:
        if self._temp_root is None:
            return None
        self._temp_root.mkdir(parents=True, exist_ok=True)
        free_bytes = shutil.disk_usage(self._temp_root).free
        if free_bytes < MIN_EDGE_TEMP_FREE_BYTES:
            raise OSError(
                "Edge TTS temporary storage has insufficient free space: "
                f"{free_bytes} bytes available, "
                f"{MIN_EDGE_TEMP_FREE_BYTES} bytes required."
            )
        return str(self._temp_root)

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
            if _file_size(audio_path) > MAX_EDGE_AUDIO_BYTES:
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task
                raise EdgeTTSPlaybackError(
                    "audio_too_large",
                    "Edge TTS synthesis exceeded the "
                    f"{MAX_EDGE_AUDIO_BYTES}-byte audio limit.",
                )
            await asyncio.sleep(0.1)
        await task
        if _file_size(audio_path) > MAX_EDGE_AUDIO_BYTES:
            raise EdgeTTSPlaybackError(
                "audio_too_large",
                "Edge TTS synthesis exceeded the "
                f"{MAX_EDGE_AUDIO_BYTES}-byte audio limit.",
            )

    def _play_audio(self, audio_path: Path, *, max_seconds: int) -> None:
        loop = QEventLoop()
        player = QMediaPlayer()
        audio_output = QAudioOutput()
        audio_output.setVolume(1.0)
        player.setAudioOutput(audio_output)
        player.setSource(QUrl.fromLocalFile(str(audio_path)))

        timeout = QTimer()
        timeout.setSingleShot(True)
        stop_timer = QTimer()
        stop_timer.setInterval(80)
        outcome = {"reason_code": "", "detail": ""}

        def finish(reason_code: str, detail: str = "") -> None:
            if outcome["reason_code"]:
                return
            outcome["reason_code"] = reason_code
            outcome["detail"] = detail
            loop.quit()

        def on_timeout() -> None:
            if self._stop_event.is_set():
                finish("cancelled")
            else:
                finish(
                    "timeout",
                    f"Edge TTS playback timed out after {max_seconds} seconds.",
                )

        def on_stop_poll() -> None:
            if self._stop_event.is_set():
                finish("cancelled")

        def on_media_status(status: object) -> None:
            if status == QMediaPlayer.MediaStatus.EndOfMedia:
                finish("completed")
            elif status == QMediaPlayer.MediaStatus.InvalidMedia:
                finish(
                    "invalid_media",
                    str(player.errorString()).strip()
                    or "Edge TTS returned invalid audio.",
                )

        def on_player_error(*_args: object) -> None:
            finish(
                "playback_error",
                str(player.errorString()).strip()
                or "Edge TTS audio playback failed.",
            )

        timeout.timeout.connect(on_timeout)
        stop_timer.timeout.connect(on_stop_poll)
        player.mediaStatusChanged.connect(on_media_status)
        player.errorOccurred.connect(on_player_error)

        try:
            player.play()
            timeout.start(max_seconds * 1000)
            stop_timer.start()
            if not outcome["reason_code"]:
                loop.exec()
        finally:
            timeout.stop()
            stop_timer.stop()
            player.stop()

        reason_code = outcome["reason_code"]
        if self._stop_event.is_set() or reason_code == "cancelled":
            return
        if reason_code == "completed":
            return
        if reason_code == "timeout":
            raise TimeoutError(outcome["detail"])
        raise EdgeTTSPlaybackError(
            reason_code or "playback_interrupted",
            outcome["detail"] or "Edge TTS audio playback ended unexpectedly.",
        )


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


def _file_size(path: Path) -> int:
    try:
        return path.stat().st_size
    except OSError:
        return 0
