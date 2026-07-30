from __future__ import annotations

SUPPORTED_VAD_FRAME_DURATIONS_MS = (10, 20, 30)
MIN_SPEECH_FRAMES = 5
MAX_SPEECH_DURATION_MS = 20_000


def max_speech_frames(frame_duration_ms: int) -> int:
    if frame_duration_ms not in SUPPORTED_VAD_FRAME_DURATIONS_MS:
        raise ValueError(
            "frame_duration_ms must be one of "
            f"{SUPPORTED_VAD_FRAME_DURATIONS_MS}"
        )
    return MAX_SPEECH_DURATION_MS // frame_duration_ms
