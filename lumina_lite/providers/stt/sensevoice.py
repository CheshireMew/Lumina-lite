from __future__ import annotations

import hashlib
import logging
import os
import re
import shutil
import subprocess
import tarfile
import threading
import urllib.error
import urllib.request
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Callable, Protocol, cast
from uuid import uuid4

from lumina_lite.atomic_io import atomic_write_text
from lumina_lite.subprocess_environment import run_external_process

try:
    import numpy as np
    _NUMPY_AVAILABLE = True
except ModuleNotFoundError:  # pragma: no cover - optional runtime dependency.
    _NUMPY_AVAILABLE = False

try:
    import sherpa_onnx
    _SHERPA_ONNX_AVAILABLE = True
except ModuleNotFoundError:  # pragma: no cover - optional runtime dependency.
    _SHERPA_ONNX_AVAILABLE = False

if TYPE_CHECKING:
    from numpy.typing import NDArray


logger = logging.getLogger("lumina_lite.stt.sensevoice")


class _SenseVoiceResult(Protocol):
    text: str


class _SenseVoiceStream(Protocol):
    result: _SenseVoiceResult

    def accept_waveform(self, sample_rate: int, samples: NDArray[np.float32]) -> None:
        ...


class _OfflineRecognizer(Protocol):
    def create_stream(self) -> _SenseVoiceStream:
        ...

    def decode_stream(self, stream: _SenseVoiceStream) -> None:
        ...


class _DownloadResponse(Protocol):
    headers: object
    status: int

    def read(self, amount: int = -1) -> bytes:
        ...

    def close(self) -> None:
        ...


class ModelNotPreparedError(RuntimeError):
    pass


class ModelStoragePolicyError(RuntimeError):
    def __init__(
        self,
        reason_code: str,
        message: str,
        *,
        artifact_path: Path | None = None,
    ) -> None:
        super().__init__(message)
        self.reason_code = reason_code
        self.artifact_path = artifact_path


@dataclass(frozen=True)
class SenseVoiceStoragePolicy:
    max_archive_bytes: int
    max_model_bytes: int
    max_tokens_bytes: int
    max_member_count: int
    max_unpacked_bytes: int
    min_free_bytes: int

    @property
    def extraction_reserve_bytes(self) -> int:
        return self.max_model_bytes + self.max_tokens_bytes


@dataclass(frozen=True)
class ModelPreparationStatus:
    phase: str = "idle"
    downloaded_bytes: int = 0
    total_bytes: int = 0
    message: str = ""
    error: str = ""
    reason_code: str = ""
    resumable: bool = False

    @property
    def ready(self) -> bool:
        return self.phase == "ready"

    @property
    def active(self) -> bool:
        return self.phase in {"downloading", "verifying", "extracting"}


MODEL_URL = (
    "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/"
    "sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2025-09-09.tar.bz2"
)
MODEL_FOLDER = "sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2025-09-09"
_ACTIVE_MODEL_MARKER = "active-model.sha256"
_MODEL_VERSIONS_FOLDER = "versions"
_MIB = 1024 * 1024
SENSEVOICE_STORAGE_POLICY = SenseVoiceStoragePolicy(
    # The pinned archive is 165,783,878 bytes; these limits leave room for
    # packaging variance without permitting an unbounded download or expansion.
    max_archive_bytes=256 * _MIB,
    max_model_bytes=512 * _MIB,
    max_tokens_bytes=16 * _MIB,
    max_member_count=128,
    max_unpacked_bytes=640 * _MIB,
    min_free_bytes=512 * _MIB,
)
_TRANSFER_CHUNK_BYTES = _MIB


class SenseVoiceSTTProvider:
    provider_id = "sensevoice"

    def __init__(self, *, model_dir: str | Path, device: str = "auto") -> None:
        self.model_dir = Path(model_dir)
        self.device = device
        self.recognizer: _OfflineRecognizer | None = None
        self.active_provider = "none"
        self._stop_event = threading.Event()
        self._model_cancel_event = threading.Event()
        self._preparation_lock = threading.Lock()
        self._preparation_state_lock = threading.Lock()
        self._preparation_active = False
        self._status_lock = threading.Lock()
        self._download_lock = threading.Lock()
        self._download_response: _DownloadResponse | None = None
        self._partial_download_resumable = False
        self._preparation_status = ModelPreparationStatus(
            phase="ready" if self.model_ready else "idle",
            message="Model is ready." if self.model_ready else "Model download has not started.",
        )

    @property
    def available(self) -> bool:
        return _SHERPA_ONNX_AVAILABLE and _NUMPY_AVAILABLE

    @property
    def unavailable_reason(self) -> str:
        missing: list[str] = []
        if not _NUMPY_AVAILABLE:
            missing.append("numpy")
        if not _SHERPA_ONNX_AVAILABLE:
            missing.append("sherpa-onnx")
        if missing:
            return "缺少 STT 依赖：" + ", ".join(missing)
        return ""

    @property
    def model_ready(self) -> bool:
        active_dir = self._active_model_dir()
        return (
            active_dir is not None
            and self._find_model_file() is not None
            and (active_dir / "tokens.txt").is_file()
        )

    def model_preparation_status(self) -> ModelPreparationStatus:
        with self._status_lock:
            status = self._preparation_status
        if not status.active and self.model_ready and not status.ready:
            status = ModelPreparationStatus(phase="ready", message="Model is ready.")
            with self._status_lock:
                self._preparation_status = status
        return status

    def prepare_model(
        self,
        on_status: Callable[[ModelPreparationStatus], None] | None = None,
    ) -> ModelPreparationStatus:
        with self._preparation_lock:
            with self._preparation_state_lock:
                self._model_cancel_event.clear()
                self._preparation_active = True
            try:
                if self.model_ready:
                    return self._set_preparation_status(
                        ModelPreparationStatus(phase="ready", message="Model is ready."),
                        on_status=on_status,
                    )
                self.model_dir.mkdir(parents=True, exist_ok=True)
                archive_path = self.model_dir / "model.tar.bz2"
                partial_path = archive_path.with_suffix(archive_path.suffix + ".part")
                try:
                    self._download_model_archive(
                        partial_path,
                        archive_path,
                        on_status=on_status,
                    )
                    self._raise_if_model_preparation_cancelled()
                    archive_size = archive_path.stat().st_size
                    self._set_preparation_status(
                        ModelPreparationStatus(
                            phase="verifying",
                            downloaded_bytes=archive_size,
                            total_bytes=archive_size,
                            message="Verifying the downloaded model archive.",
                        ),
                        on_status,
                    )
                    self._verify_model_archive(archive_path)
                    self._raise_if_model_preparation_cancelled()
                    self._set_preparation_status(
                        ModelPreparationStatus(
                            phase="extracting",
                            downloaded_bytes=archive_size,
                            total_bytes=archive_size,
                            message="Extracting the speech model.",
                        ),
                        on_status,
                    )
                    self._extract_archive(archive_path)
                    if not self.model_ready:
                        raise RuntimeError(
                            "SenseVoice archive did not contain the required model files."
                        )
                except InterruptedError:
                    return self._set_cancelled_preparation_status(
                        partial_path,
                        archive_path,
                        on_status,
                    )
                except Exception as exc:
                    if self._model_cancel_event.is_set() or self._stop_event.is_set():
                        return self._set_cancelled_preparation_status(
                            partial_path,
                            archive_path,
                            on_status,
                        )
                    if isinstance(exc, ModelStoragePolicyError):
                        self._discard_unsafe_artifact(exc.artifact_path)
                    self._discard_unresumable_partial(partial_path)
                    logger.exception("SENSEVOICE MODEL PREPARATION FAILED")
                    downloaded, total, resumable = self._preparation_artifact_progress(
                        partial_path,
                        archive_path,
                    )
                    return self._set_preparation_status(
                        ModelPreparationStatus(
                            phase="error",
                            downloaded_bytes=downloaded,
                            total_bytes=total,
                            message="Model preparation failed.",
                            error=str(exc),
                            reason_code=str(
                                getattr(
                                    exc,
                                    "reason_code",
                                    "model_preparation_failed",
                                )
                            ),
                            resumable=resumable,
                        ),
                        on_status,
                    )
                try:
                    archive_path.unlink(missing_ok=True)
                except OSError:
                    logger.warning(
                        "SenseVoice model is ready, but its downloaded archive could not be cleaned up.",
                        exc_info=True,
                    )
                return self._set_preparation_status(
                    ModelPreparationStatus(
                        phase="ready",
                        downloaded_bytes=archive_size,
                        total_bytes=archive_size,
                        message="Model is ready.",
                    ),
                    on_status,
                )
            finally:
                with self._preparation_state_lock:
                    self._preparation_active = False
                    self._model_cancel_event.clear()

    def cancel_model_preparation(self) -> None:
        with self._preparation_state_lock:
            active = self._preparation_active
            if active:
                self._model_cancel_event.set()
        if active:
            self._close_download_response()

    def transcribe(self, audio_path: str) -> str:
        if not _NUMPY_AVAILABLE:
            raise RuntimeError(self.unavailable_reason)
        try:
            import soundfile as sf
        except ModuleNotFoundError as exc:
            raise RuntimeError("soundfile is required to transcribe audio files.") from exc
        audio, sample_rate = sf.read(audio_path, dtype="float32", always_2d=False)
        if sample_rate != 16000:
            raise RuntimeError("SenseVoice expects 16 kHz audio.")
        if getattr(audio, "ndim", 1) > 1:
            audio = audio[:, 0]
        return self.transcribe_audio(audio)

    def transcribe_audio(self, audio_data: object) -> str:
        if not self.available:
            raise RuntimeError(self.unavailable_reason)
        self._raise_if_stopped()
        self._ensure_initialized()
        self._raise_if_stopped()
        prepared_audio = _prepare_audio_for_sensevoice(audio_data)
        if prepared_audio.size == 0:
            return ""
        recognizer = self.recognizer
        if recognizer is None:
            raise RuntimeError("SenseVoice recognizer initialization failed.")
        stream = recognizer.create_stream()
        stream.accept_waveform(16000, prepared_audio)
        recognizer.decode_stream(stream)
        self._raise_if_stopped()
        return _clean_sensevoice_text(stream.result.text.strip())

    def start(self) -> None:
        with self._preparation_state_lock:
            self._stop_event.clear()
            if not self._preparation_active:
                self._model_cancel_event.clear()

    def stop(self) -> None:
        with self._preparation_state_lock:
            self._stop_event.set()
            self._model_cancel_event.set()
            active = self._preparation_active
        if active:
            self._close_download_response()

    def _close_download_response(self) -> None:
        with self._download_lock:
            response = self._download_response
            self._download_response = None
        if response is not None:
            try:
                response.close()
            except Exception:
                logger.debug("SenseVoice download response was already closed.", exc_info=True)

    def _ensure_initialized(self) -> None:
        if self.recognizer is not None:
            return
        if not self.model_ready:
            raise ModelNotPreparedError(
                "SenseVoice model is not installed. Prepare the model in Voice settings before using speech input."
            )
        model_path = self._find_model_file()
        active_dir = self._active_model_dir()
        tokens_path = active_dir / "tokens.txt" if active_dir is not None else None
        if not model_path or tokens_path is None or not tokens_path.is_file():
            raise FileNotFoundError(f"SenseVoice model files are missing in {self.model_dir}")
        provider = self._select_provider()
        try:
            self.recognizer = self._create_recognizer(model_path, tokens_path, provider)
            self.active_provider = provider
        except Exception:
            if provider == "cuda":
                logger.exception("SENSEVOICE CUDA INITIALIZATION FAILED; falling back to CPU")
                self.recognizer = self._create_recognizer(model_path, tokens_path, "cpu")
                self.active_provider = "cpu"
            else:
                raise

    def _create_recognizer(
        self,
        model_path: Path,
        tokens_path: Path,
        provider: str,
    ) -> _OfflineRecognizer:
        if not _SHERPA_ONNX_AVAILABLE:
            raise RuntimeError(self.unavailable_reason)
        return cast(
            _OfflineRecognizer,
            sherpa_onnx.OfflineRecognizer.from_sense_voice(
                model=str(model_path),
                tokens=str(tokens_path),
                num_threads=2,
                use_itn=True,
                debug=False,
                provider=provider,
            ),
        )

    def _download_model_archive(
        self,
        partial_path: Path,
        archive_path: Path,
        *,
        on_status: Callable[[ModelPreparationStatus], None] | None,
    ) -> None:
        self._raise_if_model_preparation_cancelled()
        self._partial_download_resumable = False
        if archive_path.is_file():
            try:
                self._verify_model_archive(archive_path)
            except (OSError, tarfile.TarError):
                pass
            else:
                return
        if partial_path.is_file():
            try:
                self._verify_model_archive(partial_path)
            except (OSError, tarfile.TarError):
                pass
            else:
                partial_path.replace(archive_path)
                return
        resumed_bytes = _file_size(partial_path)
        if resumed_bytes:
            _validate_archive_size(partial_path)
            self._partial_download_resumable = True
        self._require_storage_capacity(
            partial_path.parent,
            _pending_download_storage_bytes(
                downloaded_bytes=resumed_bytes,
                total_bytes=0,
            ),
            operation="download or resume the SenseVoice model",
        )
        response = self._open_model_download(partial_path, resumed_bytes=resumed_bytes)
        if response is None:
            self._partial_download_resumable = False
            return
        resumed_bytes = _file_size(partial_path)
        try:
            self._raise_if_model_preparation_cancelled()
        except InterruptedError:
            response.close()
            raise
        with closing(response):
            with self._download_lock:
                self._download_response = response
            try:
                status_code = int(getattr(response, "status", 0) or 0)
                appending = resumed_bytes > 0 and status_code == 206
                downloaded = resumed_bytes if appending else 0
                total = _download_total_bytes(
                    getattr(response, "headers", None),
                    resumed_bytes=downloaded,
                    partial_response=appending,
                )
                if total > SENSEVOICE_STORAGE_POLICY.max_archive_bytes:
                    raise ModelStoragePolicyError(
                        "archive_too_large",
                        "SenseVoice download declared an archive larger than the "
                        f"{SENSEVOICE_STORAGE_POLICY.max_archive_bytes}-byte limit.",
                        artifact_path=partial_path,
                    )
                if total and total < downloaded:
                    raise ModelStoragePolicyError(
                        "invalid_download_size",
                        "SenseVoice download declared a total smaller than the "
                        "existing partial archive.",
                        artifact_path=partial_path,
                    )
                self._partial_download_resumable = bool(
                    appending
                    or _response_accepts_byte_ranges(
                        getattr(response, "headers", None)
                    )
                )
                self._require_storage_capacity(
                    partial_path.parent,
                    _pending_download_storage_bytes(
                        downloaded_bytes=downloaded,
                        total_bytes=total,
                    ),
                    operation="download the SenseVoice model",
                )
                mode = "ab" if appending else "wb"
                self._set_preparation_status(
                    ModelPreparationStatus(
                        phase="downloading",
                        downloaded_bytes=downloaded,
                        total_bytes=total,
                        message="Downloading the speech model.",
                        resumable=(
                            downloaded > 0 and self._partial_download_resumable
                        ),
                    ),
                    on_status,
                )
                with partial_path.open(mode) as handle:
                    while True:
                        self._raise_if_model_preparation_cancelled()
                        chunk = response.read(_TRANSFER_CHUNK_BYTES)
                        if not chunk:
                            break
                        next_downloaded = downloaded + len(chunk)
                        if (
                            next_downloaded
                            > SENSEVOICE_STORAGE_POLICY.max_archive_bytes
                        ):
                            raise ModelStoragePolicyError(
                                "archive_too_large",
                                "SenseVoice download exceeded the "
                                f"{SENSEVOICE_STORAGE_POLICY.max_archive_bytes}-byte "
                                "archive limit.",
                                artifact_path=partial_path,
                            )
                        if total and next_downloaded > total:
                            raise ModelStoragePolicyError(
                                "download_exceeded_declared_size",
                                "SenseVoice download exceeded the size declared by "
                                "the server.",
                                artifact_path=partial_path,
                            )
                        pending_after_write = _pending_download_storage_bytes(
                            downloaded_bytes=next_downloaded,
                            total_bytes=total,
                        )
                        self._require_storage_capacity(
                            partial_path.parent,
                            len(chunk) + pending_after_write,
                            operation="write the next SenseVoice download block",
                        )
                        handle.write(chunk)
                        downloaded = next_downloaded
                        self._require_storage_capacity(
                            partial_path.parent,
                            pending_after_write,
                            operation="continue the SenseVoice download",
                        )
                        self._set_preparation_status(
                            ModelPreparationStatus(
                                phase="downloading",
                                downloaded_bytes=downloaded,
                                total_bytes=total,
                                message="Downloading the speech model.",
                                resumable=self._partial_download_resumable,
                            ),
                            on_status,
                        )
                    handle.flush()
                    os.fsync(handle.fileno())
            finally:
                with self._download_lock:
                    if self._download_response is response:
                        self._download_response = None
        self._raise_if_model_preparation_cancelled()
        if total and downloaded != total:
            raise OSError(
                f"Incomplete SenseVoice model download: expected {total} bytes, received {downloaded}."
            )
        if downloaded <= 0:
            raise OSError("SenseVoice model download returned an empty response.")
        self._verify_model_archive(partial_path)
        partial_path.replace(archive_path)
        self._partial_download_resumable = False

    def _raise_if_stopped(self) -> None:
        if self._stop_event.is_set():
            raise InterruptedError("SenseVoice operation was cancelled.")

    def _raise_if_model_preparation_cancelled(self) -> None:
        if self._model_cancel_event.is_set() or self._stop_event.is_set():
            raise InterruptedError("SenseVoice model preparation was cancelled.")

    def _set_preparation_status(
        self,
        status: ModelPreparationStatus,
        on_status: Callable[[ModelPreparationStatus], None] | None,
    ) -> ModelPreparationStatus:
        with self._status_lock:
            self._preparation_status = status
        if on_status is not None:
            try:
                on_status(status)
            except Exception:
                logger.exception("SENSEVOICE MODEL STATUS CALLBACK FAILED")
        return status

    def _set_cancelled_preparation_status(
        self,
        partial_path: Path,
        archive_path: Path,
        on_status: Callable[[ModelPreparationStatus], None] | None,
    ) -> ModelPreparationStatus:
        self._discard_unresumable_partial(partial_path)
        downloaded, total, resumable = self._preparation_artifact_progress(
            partial_path,
            archive_path,
        )
        return self._set_preparation_status(
            ModelPreparationStatus(
                phase="cancelled",
                downloaded_bytes=downloaded,
                total_bytes=total,
                message="Model preparation was cancelled.",
                resumable=resumable,
            ),
            on_status,
        )

    def _preparation_artifact_progress(
        self,
        partial_path: Path,
        archive_path: Path,
    ) -> tuple[int, int, bool]:
        artifact_size = max(_file_size(partial_path), _file_size(archive_path))
        status_total = self.model_preparation_status().total_bytes
        partial_resumable = self._partial_can_resume(partial_path)
        archive_retryable = (
            archive_path.is_file()
            and 0 < _file_size(archive_path)
            <= SENSEVOICE_STORAGE_POLICY.max_archive_bytes
        )
        return (
            artifact_size,
            max(artifact_size, status_total),
            partial_resumable or archive_retryable,
        )

    def _partial_can_resume(self, partial_path: Path) -> bool:
        size = _file_size(partial_path)
        return bool(
            self._partial_download_resumable
            and partial_path.is_file()
            and 0 < size <= SENSEVOICE_STORAGE_POLICY.max_archive_bytes
        )

    def _discard_unresumable_partial(self, partial_path: Path) -> None:
        if partial_path.is_file() and not self._partial_can_resume(partial_path):
            self._discard_unsafe_artifact(partial_path)

    def _discard_unsafe_artifact(self, artifact_path: Path | None) -> None:
        if artifact_path is None or not artifact_path.is_file():
            return
        try:
            artifact_path.unlink()
        except OSError:
            logger.warning(
                "SenseVoice unsafe preparation artifact could not be removed: %s",
                artifact_path,
                exc_info=True,
            )

    def _open_model_download(
        self,
        partial_path: Path,
        *,
        resumed_bytes: int,
    ) -> _DownloadResponse | None:
        headers = {"Range": f"bytes={resumed_bytes}-"} if resumed_bytes else {}
        request = urllib.request.Request(MODEL_URL, headers=headers)
        try:
            response = cast(
                _DownloadResponse,
                urllib.request.urlopen(request, timeout=30),
            )
        except urllib.error.HTTPError as exc:
            if exc.code != 416 or not resumed_bytes:
                raise
            try:
                self._verify_model_archive(partial_path)
            except (OSError, tarfile.TarError):
                fresh_request = urllib.request.Request(MODEL_URL)
                return cast(
                    _DownloadResponse,
                    urllib.request.urlopen(fresh_request, timeout=30),
                )
            partial_path.replace(self.model_dir / "model.tar.bz2")
            return None
        status_code = int(getattr(response, "status", 0) or 0)
        if (
            resumed_bytes
            and status_code == 206
            and not _content_range_starts_at(
                getattr(response, "headers", None),
                resumed_bytes,
            )
        ):
            response.close()
            fresh_request = urllib.request.Request(MODEL_URL)
            return cast(
                _DownloadResponse,
                urllib.request.urlopen(fresh_request, timeout=30),
            )
        return response

    def _verify_model_archive(self, archive_path: Path) -> None:
        _validate_archive_size(archive_path)
        with tarfile.open(archive_path, "r:bz2") as archive:
            _required_model_archive_members(
                archive,
                archive_path=archive_path,
                cancel=self._raise_if_model_preparation_cancelled,
            )

    def _extract_archive(self, archive_path: Path) -> None:
        archive_digest = self._archive_sha256(archive_path)
        versions_dir = self.model_dir / _MODEL_VERSIONS_FOLDER
        versions_dir.mkdir(parents=True, exist_ok=True)
        generation_dir = versions_dir / archive_digest
        if self._generation_ready(generation_dir):
            self._raise_if_model_preparation_cancelled()
            self._activate_model_generation(archive_digest)
            return

        installing_dir = versions_dir / f".installing-{archive_digest}"
        installing_dir.mkdir(parents=True, exist_ok=True)
        _validate_archive_size(archive_path)
        with tarfile.open(archive_path, "r:bz2") as archive:
            members = _required_model_archive_members(
                archive,
                archive_path=archive_path,
                cancel=self._raise_if_model_preparation_cancelled,
            )
            remaining_extraction_bytes = sum(
                member.size for member in members.values()
            )
            self._require_storage_capacity(
                installing_dir,
                remaining_extraction_bytes,
                operation="extract the SenseVoice model",
            )
            for output_name, member in members.items():
                self._raise_if_model_preparation_cancelled()
                source = archive.extractfile(member)
                if source is None:
                    raise tarfile.ReadError(
                        f"SenseVoice archive could not read {member.name}."
                    )
                stage_path = installing_dir / output_name
                output_limit = _required_member_size_limit(output_name)
                written = 0
                with source, stage_path.open("wb") as target:
                    while True:
                        self._raise_if_model_preparation_cancelled()
                        chunk = source.read(_TRANSFER_CHUNK_BYTES)
                        if not chunk:
                            break
                        next_written = written + len(chunk)
                        if next_written > output_limit:
                            raise ModelStoragePolicyError(
                                _required_member_size_reason(output_name),
                                f"SenseVoice archive {output_name} exceeded its "
                                f"{output_limit}-byte extraction limit.",
                                artifact_path=archive_path,
                            )
                        if next_written > member.size:
                            raise ModelStoragePolicyError(
                                "archive_member_size_mismatch",
                                f"SenseVoice archive {member.name} expanded beyond "
                                "its declared size.",
                                artifact_path=archive_path,
                            )
                        pending_after_write = (
                            remaining_extraction_bytes - len(chunk)
                        )
                        self._require_storage_capacity(
                            installing_dir,
                            len(chunk) + pending_after_write,
                            operation=f"write SenseVoice {output_name}",
                        )
                        target.write(chunk)
                        written = next_written
                        remaining_extraction_bytes = pending_after_write
                        self._require_storage_capacity(
                            installing_dir,
                            remaining_extraction_bytes,
                            operation="continue extracting the SenseVoice model",
                        )
                    target.flush()
                    os.fsync(target.fileno())
                if written != member.size:
                    raise tarfile.ReadError(
                        f"SenseVoice archive {member.name} ended at {written} bytes; "
                        f"{member.size} bytes were declared."
                    )
        self._raise_if_model_preparation_cancelled()
        if not self._generation_ready(installing_dir):
            raise RuntimeError("Extracted SenseVoice generation is incomplete.")
        if generation_dir.exists():
            archived_generation = versions_dir / (
                f".incomplete-{archive_digest}-{uuid4().hex}"
            )
            generation_dir.replace(archived_generation)
        installing_dir.replace(generation_dir)
        self._raise_if_model_preparation_cancelled()
        self._activate_model_generation(archive_digest)

    def _find_model_file(self) -> Path | None:
        active_dir = self._active_model_dir()
        if active_dir is None:
            return None
        for name in ("model.int8.onnx", "model.onnx"):
            path = active_dir / name
            if path.is_file():
                return path
        return None

    def _active_model_dir(self) -> Path | None:
        marker = self.model_dir / _ACTIVE_MODEL_MARKER
        if not marker.is_file():
            return None
        try:
            with marker.open("rb") as marker_file:
                raw_generation = marker_file.read(66)
            if len(raw_generation) > 65:
                return None
            generation = raw_generation.decode("ascii").strip().lower()
        except (OSError, UnicodeDecodeError):
            return None
        if re.fullmatch(r"[0-9a-f]{64}", generation) is None:
            return None
        generation_dir = self.model_dir / _MODEL_VERSIONS_FOLDER / generation
        return generation_dir if self._generation_ready(generation_dir) else None

    @staticmethod
    def _generation_ready(generation_dir: Path) -> bool:
        return (
            generation_dir.is_dir()
            and (generation_dir / "tokens.txt").is_file()
            and any(
                (generation_dir / name).is_file()
                for name in ("model.int8.onnx", "model.onnx")
            )
        )

    def _activate_model_generation(self, generation: str) -> None:
        generation_dir = self.model_dir / _MODEL_VERSIONS_FOLDER / generation
        if not self._generation_ready(generation_dir):
            raise RuntimeError("SenseVoice model generation is incomplete.")
        atomic_write_text(
            self.model_dir / _ACTIVE_MODEL_MARKER,
            generation + "\n",
        )

    def _archive_sha256(self, archive_path: Path) -> str:
        expected_size = _validate_archive_size(archive_path)
        digest = hashlib.sha256()
        hashed_bytes = 0
        with archive_path.open("rb") as handle:
            while True:
                self._raise_if_model_preparation_cancelled()
                chunk = handle.read(_TRANSFER_CHUNK_BYTES)
                if not chunk:
                    break
                hashed_bytes += len(chunk)
                if hashed_bytes > SENSEVOICE_STORAGE_POLICY.max_archive_bytes:
                    raise ModelStoragePolicyError(
                        "archive_too_large",
                        "SenseVoice archive grew beyond the configured size limit "
                        "during verification.",
                        artifact_path=archive_path,
                    )
                digest.update(chunk)
        if hashed_bytes != expected_size:
            raise OSError(
                "SenseVoice archive changed while its integrity digest was computed."
            )
        return digest.hexdigest()

    def _require_storage_capacity(
        self,
        path: Path,
        pending_write_bytes: int,
        *,
        operation: str,
    ) -> None:
        self._raise_if_model_preparation_cancelled()
        required = max(0, pending_write_bytes) + SENSEVOICE_STORAGE_POLICY.min_free_bytes
        free = shutil.disk_usage(path).free
        if free < required:
            raise ModelStoragePolicyError(
                "insufficient_disk_space",
                f"SenseVoice cannot {operation}: {required} bytes must remain "
                f"available, but only {free} bytes are free.",
            )

    def _select_provider(self) -> str:
        requested = (os.environ.get("LUMINA_STT_PROVIDER") or self.device or "auto").lower()
        if requested in {"cpu", "cuda"}:
            if requested == "cuda" and not self._cuda_runtime_available():
                return "cpu"
            return requested
        return "cuda" if self._cuda_runtime_available() else "cpu"

    def _cuda_runtime_available(self) -> bool:
        if not _SHERPA_ONNX_AVAILABLE:
            return False
        version = str(getattr(sherpa_onnx, "__version__", ""))
        package_dir = Path(getattr(sherpa_onnx, "__file__", "")).parent
        cuda_provider = package_dir / "lib" / "onnxruntime_providers_cuda.dll"
        if "+cuda" not in version and not cuda_provider.exists():
            return False
        command = ["nvidia-smi", "-L"]
        try:
            result = run_external_process(
                command,
                capture_output=True,
                text=True,
                timeout=3,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            return False
        return result.returncode == 0 and bool(result.stdout.strip())


def _file_size(path: Path) -> int:
    try:
        return path.stat().st_size
    except OSError:
        return 0


def _validate_archive_size(archive_path: Path) -> int:
    size = archive_path.stat().st_size
    if size <= 0:
        raise ModelStoragePolicyError(
            "invalid_archive_size",
            "SenseVoice archive is empty.",
            artifact_path=archive_path,
        )
    if size > SENSEVOICE_STORAGE_POLICY.max_archive_bytes:
        raise ModelStoragePolicyError(
            "archive_too_large",
            f"SenseVoice archive exceeds the "
            f"{SENSEVOICE_STORAGE_POLICY.max_archive_bytes}-byte limit.",
            artifact_path=archive_path,
        )
    return size


def _pending_download_storage_bytes(
    *,
    downloaded_bytes: int,
    total_bytes: int,
) -> int:
    target_size = total_bytes or SENSEVOICE_STORAGE_POLICY.max_archive_bytes
    remaining_archive = max(0, target_size - downloaded_bytes)
    return (
        remaining_archive
        + SENSEVOICE_STORAGE_POLICY.extraction_reserve_bytes
    )


def _download_total_bytes(
    headers: object,
    *,
    resumed_bytes: int,
    partial_response: bool,
) -> int:
    getter = getattr(headers, "get", None)
    if not callable(getter):
        return 0
    content_range = str(getter("Content-Range") or "")
    if partial_response and "/" in content_range:
        raw_total = content_range.rsplit("/", 1)[1].strip()
        if raw_total.isdigit():
            return int(raw_total)
    raw_length = str(getter("Content-Length") or "").strip()
    if not raw_length.isdigit():
        return 0
    length = int(raw_length)
    return resumed_bytes + length if partial_response else length


def _content_range_starts_at(headers: object, expected_start: int) -> bool:
    getter = getattr(headers, "get", None)
    if not callable(getter):
        return False
    value = str(getter("Content-Range") or "").strip()
    match = re.fullmatch(r"bytes\s+(\d+)-\d+/(?:\d+|\*)", value, flags=re.IGNORECASE)
    return match is not None and int(match.group(1)) == expected_start


def _response_accepts_byte_ranges(headers: object) -> bool:
    getter = getattr(headers, "get", None)
    if not callable(getter):
        return False
    return "bytes" in str(getter("Accept-Ranges") or "").lower()


def _required_model_archive_members(
    archive: tarfile.TarFile,
    *,
    archive_path: Path,
    cancel: Callable[[], None] | None = None,
) -> dict[str, tarfile.TarInfo]:
    candidates: dict[str, list[tarfile.TarInfo]] = {
        "model.int8.onnx": [],
        "model.onnx": [],
        "tokens.txt": [],
    }
    member_count = 0
    unpacked_bytes = 0
    while True:
        if cancel is not None:
            cancel()
        member = archive.next()
        if member is None:
            break
        member_count += 1
        if member_count > SENSEVOICE_STORAGE_POLICY.max_member_count:
            raise ModelStoragePolicyError(
                "archive_member_count_exceeded",
                "SenseVoice archive contains more than "
                f"{SENSEVOICE_STORAGE_POLICY.max_member_count} members.",
                artifact_path=archive_path,
            )
        if member.size < 0:
            raise ModelStoragePolicyError(
                "invalid_archive_member_size",
                f"SenseVoice archive member {member.name} has a negative size.",
                artifact_path=archive_path,
            )
        if member.size > SENSEVOICE_STORAGE_POLICY.max_model_bytes:
            raise ModelStoragePolicyError(
                "archive_member_too_large",
                f"SenseVoice archive member {member.name} exceeds the "
                f"{SENSEVOICE_STORAGE_POLICY.max_model_bytes}-byte member limit.",
                artifact_path=archive_path,
            )
        unpacked_bytes += member.size
        if unpacked_bytes > SENSEVOICE_STORAGE_POLICY.max_unpacked_bytes:
            raise ModelStoragePolicyError(
                "archive_unpacked_size_exceeded",
                "SenseVoice archive declares more than "
                f"{SENSEVOICE_STORAGE_POLICY.max_unpacked_bytes} unpacked bytes.",
                artifact_path=archive_path,
            )
        output_name = Path(member.name).name
        if not member.isfile() or output_name not in candidates:
            continue
        output_limit = _required_member_size_limit(output_name)
        if member.size > output_limit:
            raise ModelStoragePolicyError(
                _required_member_size_reason(output_name),
                f"SenseVoice archive {output_name} exceeds the "
                f"{output_limit}-byte limit.",
                artifact_path=archive_path,
            )
        candidates[output_name].append(member)

    token_members = candidates["tokens.txt"]
    model_name = (
        "model.int8.onnx"
        if candidates["model.int8.onnx"]
        else "model.onnx"
    )
    model_members = candidates[model_name]
    if len(token_members) != 1 or len(model_members) != 1:
        raise tarfile.ReadError(
            "SenseVoice archive must contain exactly one token file and one model file."
        )
    selected = {
        model_name: model_members[0],
        "tokens.txt": token_members[0],
    }
    if any(member.size <= 0 for member in selected.values()):
        raise tarfile.ReadError("SenseVoice archive contains an empty required model file.")
    return selected


def _required_member_size_limit(output_name: str) -> int:
    if output_name == "tokens.txt":
        return SENSEVOICE_STORAGE_POLICY.max_tokens_bytes
    return SENSEVOICE_STORAGE_POLICY.max_model_bytes


def _required_member_size_reason(output_name: str) -> str:
    return (
        "tokens_file_too_large"
        if output_name == "tokens.txt"
        else "model_file_too_large"
    )


def _clean_sensevoice_text(text: str) -> str:
    return re.sub(r"<\|?[^|<>]+\|?>", "", text).strip()


def _prepare_audio_for_sensevoice(audio_data: object) -> NDArray[np.float32]:
    if not _NUMPY_AVAILABLE:
        raise RuntimeError("numpy is required for SenseVoice audio preprocessing.")
    audio = cast("NDArray[np.float32]", np.asarray(audio_data, dtype=np.float32))
    if audio.ndim > 1:
        audio = audio[:, 0]
    audio = audio.reshape(-1)
    if audio.size == 0:
        return audio
    audio = np.nan_to_num(audio, nan=0.0, posinf=0.0, neginf=0.0)
    audio = audio - float(np.mean(audio))

    peak = float(np.max(np.abs(audio))) if audio.size else 0.0
    if peak <= 0.00001:
        return np.array([], dtype=np.float32)
    if peak > 1.0:
        audio = audio / peak
        peak = 1.0

    rms = float(np.sqrt(np.mean(audio**2)))
    if 0.0 < rms < 0.04:
        gain = min(16.0, 0.06 / rms)
        audio = np.clip(audio * gain, -1.0, 1.0)
    elif peak > 0.98:
        audio = np.clip(audio / peak * 0.95, -1.0, 1.0)

    return np.ascontiguousarray(audio, dtype=np.float32)
