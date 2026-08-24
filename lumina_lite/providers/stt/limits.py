"""Compatibility exports for the former provider-owned speech limits."""

from lumina_lite.contracts.speech import (
    MAX_SPEECH_DURATION_MS,
    MIN_SPEECH_FRAMES,
    SUPPORTED_VAD_FRAME_DURATIONS_MS,
    max_speech_frames,
)

__all__ = [
    "MAX_SPEECH_DURATION_MS",
    "MIN_SPEECH_FRAMES",
    "SUPPORTED_VAD_FRAME_DURATIONS_MS",
    "max_speech_frames",
]
