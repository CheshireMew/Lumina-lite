from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol, cast

from lumina_lite.config.models import AudioSection
from lumina_lite.providers.stt.vad_processor import VADProcessor

try:
    import sounddevice as sd
    _SOUNDDEVICE_AVAILABLE = True
except ModuleNotFoundError:  # pragma: no cover - optional runtime dependency.
    _SOUNDDEVICE_AVAILABLE = False

logger = logging.getLogger(__name__)
SPEECH_SAMPLE_RATE = 16_000


class _InputStream(Protocol):
    def start(self) -> None:
        ...

    def stop(self) -> None:
        ...

    def close(self) -> None:
        ...


@dataclass(frozen=True)
class AudioInputDevice:
    index: int
    name: str
    channels: int
    sample_rate: int
    hostapi: str

    @property
    def device_id(self) -> str:
        return f"{self.hostapi}::{self.index}::{self.name}"


def list_input_devices() -> list[AudioInputDevice]:
    if not _SOUNDDEVICE_AVAILABLE:
        return []
    devices: list[AudioInputDevice] = []
    for index, device in enumerate(sd.query_devices()):
        if int(device["max_input_channels"]) <= 0:
            continue
        hostapi_name = sd.query_hostapis(device["hostapi"])["name"]
        devices.append(
            AudioInputDevice(
                index=index,
                name=str(device["name"]),
                channels=int(device["max_input_channels"]),
                sample_rate=int(device["default_samplerate"]),
                hostapi=str(hostapi_name),
            )
        )
    return devices


class MicrophoneCapture:
    def __init__(
        self,
        *,
        config: AudioSection,
        on_speech_start: Callable[[], None],
        on_speech_end: Callable[[object], None],
        on_status: Callable[[str], None],
    ) -> None:
        if not _SOUNDDEVICE_AVAILABLE:
            raise RuntimeError("sounddevice is required for microphone capture.")
        self.config = config
        self.on_speech_start = on_speech_start
        self.on_speech_end = on_speech_end
        self.on_status = on_status
        self.vad = VADProcessor(
            sample_rate=SPEECH_SAMPLE_RATE,
            frame_duration_ms=config.frame_duration_ms,
            aggressiveness=config.vad_aggressiveness,
            speech_start_threshold=config.speech_start_threshold,
            speech_end_threshold=config.speech_end_threshold,
            min_speech_frames=config.min_speech_frames,
        )
        self.frame_size = int(SPEECH_SAMPLE_RATE * config.frame_duration_ms / 1000)
        self.stream: _InputStream | None = None
        self.device_index = self._resolve_device_index(config.input_device_id)
        self._suspended = threading.Event()
        self._vad_lock = threading.Lock()

    @property
    def is_running(self) -> bool:
        return self.stream is not None

    def start(self) -> None:
        if self.stream is not None:
            return
        stream = cast(
            _InputStream,
            sd.InputStream(
                device=self.device_index,
                samplerate=SPEECH_SAMPLE_RATE,
                channels=1,
                dtype="float32",
                blocksize=self.frame_size,
                callback=self._audio_callback,
            ),
        )
        self.stream = stream
        try:
            stream.start()
            self.on_status("idle")
        except Exception:
            try:
                self.stop()
            except Exception:
                logger.exception(
                    "Microphone cleanup also failed after capture start failed"
                )
            raise

    def stop(self) -> None:
        if self.stream is None:
            return
        stream = self.stream
        self.stream = None
        errors: list[tuple[str, Exception]] = []
        try:
            stream.stop()
        except Exception as exc:
            errors.append(("stop", exc))
            logger.exception("Microphone stream stop failed")
        try:
            stream.close()
        except Exception as exc:
            errors.append(("close", exc))
            logger.exception("Microphone stream close failed")
        try:
            with self._vad_lock:
                self.vad.reset()
        except Exception as exc:
            errors.append(("vad_reset", exc))
            logger.exception("Microphone VAD reset failed")
        try:
            self.on_status("idle")
        except Exception as exc:
            errors.append(("status", exc))
            logger.exception("Microphone idle status callback failed")
        if errors:
            detail = "; ".join(
                f"{phase}={type(error).__name__}: {error}"
                for phase, error in errors
            )
            raise RuntimeError(
                f"Microphone capture shutdown failed: {detail}"
            ) from errors[0][1]

    def set_suspended(self, suspended: bool) -> None:
        if suspended:
            self._suspended.set()
            with self._vad_lock:
                self.vad.reset()
            self.on_status("idle")
        else:
            self._suspended.clear()

    def _audio_callback(
        self,
        indata: object,
        frames: int,
        time_info: object,
        status: object,
    ) -> None:
        if status:
            logger.debug("Audio input status: %s", status)
        if self._suspended.is_set():
            return
        with self._vad_lock:
            if self._suspended.is_set():
                return
            result = self.vad.process_frame(indata)
        if result.status == "speech_start":
            self.on_speech_start()
            self.on_status("listening")
        elif result.status == "speech_end" and result.audio_data is not None:
            self.on_status("thinking")
            self.on_speech_end(result.audio_data)

    def _resolve_device_index(self, device_id: str) -> int | None:
        wanted = device_id.strip()
        if not wanted or wanted.lower() == "auto":
            return None
        for device in list_input_devices():
            if device.device_id == wanted:
                return device.index
        logger.warning("Configured audio input device was not found: %s", wanted)
        return None
