from __future__ import annotations

import logging
from collections import deque
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol, cast

from lumina_lite.providers.stt.limits import (
    MIN_SPEECH_FRAMES,
    SUPPORTED_VAD_FRAME_DURATIONS_MS,
    max_speech_frames,
)

try:
    import numpy as np
    _NUMPY_AVAILABLE = True
except ModuleNotFoundError:  # pragma: no cover - optional runtime dependency.
    _NUMPY_AVAILABLE = False

try:
    import webrtcvad
    _WEBRTCVAD_AVAILABLE = True
except ModuleNotFoundError:  # pragma: no cover - optional runtime dependency.
    _WEBRTCVAD_AVAILABLE = False

if TYPE_CHECKING:
    from numpy.typing import NDArray


logger = logging.getLogger("lumina_lite.stt.vad")


class _VoiceActivityDetector(Protocol):
    def is_speech(self, buffer: bytes, sample_rate: int) -> bool:
        ...


@dataclass(frozen=True)
class VADResult:
    status: str
    audio_data: NDArray[np.float32] | None = None
    end_reason: str = ""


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
        if not _NUMPY_AVAILABLE:
            raise RuntimeError("numpy is required for VAD.")
        if frame_duration_ms not in SUPPORTED_VAD_FRAME_DURATIONS_MS:
            raise ValueError(
                "frame_duration_ms must be 10, 20, or 30 milliseconds"
            )
        maximum_speech_frames = max_speech_frames(frame_duration_ms)
        if not MIN_SPEECH_FRAMES <= min_speech_frames <= maximum_speech_frames:
            raise ValueError(
                "min_speech_frames must be between "
                f"{MIN_SPEECH_FRAMES} and {maximum_speech_frames} "
                f"for {frame_duration_ms}ms frames"
            )
        self.sample_rate = sample_rate
        self.frame_duration_ms = frame_duration_ms
        self.frame_size = int(sample_rate * frame_duration_ms / 1000)
        self.window_size = window_size
        self.speech_start_threshold = max(0.1, min(1.0, speech_start_threshold))
        self.speech_end_threshold = self._normalize_end_threshold(speech_end_threshold)
        self.min_speech_frames = min_speech_frames
        self.max_speech_frames = maximum_speech_frames
        self.vad: _VoiceActivityDetector | None = (
            cast(_VoiceActivityDetector, webrtcvad.Vad(max(0, min(3, aggressiveness))))
            if _WEBRTCVAD_AVAILABLE
            else None
        )
        self.speech_buffer: deque[bool] = deque(maxlen=window_size)
        self.pre_buffer: deque[NDArray[np.float32]] = deque(
            maxlen=int(0.5 * 1000 / frame_duration_ms)
        )
        self.audio_frames: list[NDArray[np.float32]] = []
        self.is_speaking = False
        self.noise_rms = 0.0025
        self.silence_frames = 0
        self.end_silence_frames = max(6, int(360 / frame_duration_ms))
        self._vad_error_logged = False

    def process_frame(self, frame: object) -> VADResult:
        array = cast(
            "NDArray[np.float32]",
            np.asarray(frame, dtype=np.float32).reshape(-1).copy(),
        )
        rms = float(np.sqrt(np.mean(array**2)))
        peak = float(np.max(np.abs(array))) if len(array) else 0.0
        if self.vad is None:
            is_speech = self._looks_like_voice(array, rms, peak)
        else:
            pcm = (array.clip(-1, 1) * 32767).astype(np.int16).tobytes()
            try:
                raw_speech = self.vad.is_speech(pcm, self.sample_rate)
            except Exception:
                if not self._vad_error_logged:
                    logger.exception("WEBRTCVAD PROCESSING FAILED; using conservative silence result")
                    self._vad_error_logged = True
                raw_speech = False
            is_speech = raw_speech and self._looks_like_voice(array, rms, peak)

        if rms < 0.001:
            is_speech = False

        if not self.is_speaking:
            self._update_noise_floor(rms, is_speech)

        self.speech_buffer.append(is_speech)
        speech_ratio = sum(self.speech_buffer) / len(self.speech_buffer)

        if (
            not self.is_speaking
            and len(self.speech_buffer) >= self.window_size
            and speech_ratio > self.speech_start_threshold
        ):
            self.is_speaking = True
            self.silence_frames = 0
            self.audio_frames.extend(list(self.pre_buffer))
            self.audio_frames.append(array)
            return VADResult("speech_start")

        if self.is_speaking:
            if self._is_tail_silence(is_speech, rms, peak):
                self.silence_frames += 1
            else:
                self.silence_frames = 0

        if self.is_speaking and (
            speech_ratio < self.speech_end_threshold
            or self.silence_frames >= self.end_silence_frames
        ):
            if len(self.audio_frames) < self.min_speech_frames:
                self.is_speaking = False
                self.audio_frames.clear()
                self.silence_frames = 0
                return VADResult("silence")
            return self._finish_speech(reason="trailing_silence")

        if self.is_speaking:
            self.audio_frames.append(array)
            if len(self.audio_frames) >= self.max_speech_frames:
                return self._finish_speech(reason="max_duration")
            return VADResult("speech_continue")

        self.pre_buffer.append(array)
        return VADResult("silence")

    def reset(self) -> None:
        self.is_speaking = False
        self.audio_frames.clear()
        self.pre_buffer.clear()
        self.speech_buffer.clear()
        self.silence_frames = 0

    def _finish_speech(self, *, reason: str) -> VADResult:
        self.is_speaking = False
        audio_data = np.concatenate(self.audio_frames) if self.audio_frames else np.array([])
        self.audio_frames.clear()
        self.speech_buffer.clear()
        self.silence_frames = 0
        return VADResult("speech_end", audio_data, end_reason=reason)

    def _normalize_end_threshold(self, value: float) -> float:
        min_threshold = (1 / self.window_size) + 0.001
        return max(min_threshold, min(1.0, value))

    def _looks_like_voice(
        self,
        frame: NDArray[np.float32],
        rms: float,
        peak: float,
    ) -> bool:
        rms_threshold = max(0.0025, min(0.025, self.noise_rms * 2.4 + 0.0015))
        peak_threshold = max(0.008, min(0.08, self.noise_rms * 5.0 + 0.006))
        if rms < rms_threshold or peak < peak_threshold:
            return False

        signs = np.signbit(frame)
        zero_crossing_rate = float(np.mean(signs[1:] != signs[:-1])) if len(frame) > 1 else 0.0
        if zero_crossing_rate < 0.001 or zero_crossing_rate > 0.45:
            return False

        return True

    def _update_noise_floor(self, rms: float, is_speech: bool) -> None:
        if is_speech:
            return
        sample = max(0.0005, min(0.05, rms))
        self.noise_rms = (self.noise_rms * 0.95) + (sample * 0.05)

    def _is_tail_silence(self, is_speech: bool, rms: float, peak: float) -> bool:
        if not is_speech:
            return True
        near_noise_rms = rms < max(0.004, self.noise_rms * 3.0 + 0.002)
        near_noise_peak = peak < max(0.012, self.noise_rms * 7.0 + 0.008)
        return near_noise_rms and near_noise_peak
