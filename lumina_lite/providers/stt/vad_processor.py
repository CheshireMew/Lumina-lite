from __future__ import annotations

from collections import deque
from dataclasses import dataclass

try:
    import numpy as np
except ModuleNotFoundError:  # pragma: no cover - optional runtime dependency.
    np = None  # type: ignore[assignment]

try:
    import webrtcvad
except ModuleNotFoundError:  # pragma: no cover - optional runtime dependency.
    webrtcvad = None  # type: ignore[assignment]


@dataclass(frozen=True)
class VADResult:
    status: str
    audio_data: object | None = None


class VADProcessor:
    def __init__(
        self,
        *,
        sample_rate: int = 16000,
        frame_duration_ms: int = 30,
        aggressiveness: int = 3,
        speech_start_threshold: float = 0.8,
        speech_end_threshold: float = 0.15,
        min_speech_frames: int = 15,
        window_size: int = 15,
    ) -> None:
        if np is None:
            raise RuntimeError("numpy is required for VAD.")
        self.sample_rate = sample_rate
        self.frame_duration_ms = frame_duration_ms
        self.frame_size = int(sample_rate * frame_duration_ms / 1000)
        self.window_size = window_size
        self.speech_start_threshold = max(0.1, min(1.0, speech_start_threshold))
        self.speech_end_threshold = self._normalize_end_threshold(speech_end_threshold)
        self.min_speech_frames = max(5, min_speech_frames)
        self.max_speech_frames = int(20 * 1000 / frame_duration_ms)
        self.vad = webrtcvad.Vad(max(0, min(3, aggressiveness))) if webrtcvad else None
        self.speech_buffer = deque(maxlen=window_size)
        self.pre_buffer = deque(maxlen=int(0.5 * 1000 / frame_duration_ms))
        self.audio_frames: list[object] = []
        self.is_speaking = False

    def process_frame(self, frame) -> VADResult:
        rms = float(np.sqrt(np.mean(frame**2)))
        if self.vad is None:
            is_speech = rms >= 0.01
        else:
            pcm = (frame.clip(-1, 1) * 32767).astype(np.int16).tobytes()
            try:
                is_speech = self.vad.is_speech(pcm, self.sample_rate)
            except Exception:
                is_speech = False

        if rms < 0.001:
            is_speech = False

        self.speech_buffer.append(is_speech)
        speech_ratio = sum(self.speech_buffer) / len(self.speech_buffer)

        if not self.is_speaking and speech_ratio > self.speech_start_threshold:
            self.is_speaking = True
            self.audio_frames.extend(list(self.pre_buffer))
            self.audio_frames.append(frame)
            return VADResult("speech_start")

        if self.is_speaking and speech_ratio < self.speech_end_threshold:
            if len(self.audio_frames) < self.min_speech_frames:
                self.is_speaking = False
                self.audio_frames.clear()
                return VADResult("silence")
            return self._finish_speech()

        if self.is_speaking:
            self.audio_frames.append(frame)
            if len(self.audio_frames) >= self.max_speech_frames:
                return self._finish_speech()
            return VADResult("speech_continue")

        self.pre_buffer.append(frame)
        return VADResult("silence")

    def reset(self) -> None:
        self.is_speaking = False
        self.audio_frames.clear()
        self.pre_buffer.clear()
        self.speech_buffer.clear()

    def _finish_speech(self) -> VADResult:
        self.is_speaking = False
        audio_data = np.concatenate(self.audio_frames) if self.audio_frames else np.array([])
        self.audio_frames.clear()
        return VADResult("speech_end", audio_data)

    def _normalize_end_threshold(self, value: float) -> float:
        min_threshold = (1 / self.window_size) + 0.001
        return max(min_threshold, min(1.0, value))
