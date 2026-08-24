from __future__ import annotations

import logging
import os
import re
import tarfile
import threading
import urllib.error
import urllib.request
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from typing import Callable, Protocol, cast

from lumina_lite.contracts.speech import ModelPreparationStatus
from lumina_lite.filesystem import file_size_or_zero
from lumina_lite.providers.stt.sensevoice_model_archive import (
    MODEL_ARCHIVE_EXPECTED_BYTES,
    MODEL_TRANSFER_CHUNK_BYTES,
    MODEL_URL,
    SENSEVOICE_STORAGE_POLICY,
    ModelStoragePolicyError,
    SenseVoiceModelRepository,
    validate_archive_size,
)
from lumina_lite.providers.stt.sensevoice_model_archive import (
    MODEL_FOLDER as MODEL_FOLDER,
)
from lumina_lite.providers.stt.sensevoice_model_archive import (
    SenseVoiceStoragePolicy as SenseVoiceStoragePolicy,
)

logger = logging.getLogger("lumina_lite.stt.sensevoice_model")

class _DownloadResponse(Protocol):
    headers: object
    status: int

    def read(self, amount: int = -1) -> bytes:
        ...

    def close(self) -> None:
        ...

class SenseVoiceModelInstaller:
    """Owns model download, verification, activation, and preparation state."""

    def __init__(self, model_dir: str | Path) -> None:
        self.model_dir = Path(model_dir)
        self._model_cancel_event = threading.Event()
        self._preparation_lock = threading.Lock()
        self._repository = SenseVoiceModelRepository(
            self.model_dir,
            cancel=self._raise_if_model_preparation_cancelled,
        )
        self._preparation_state_lock = threading.Lock()
        self._preparation_active = False
        self._status_lock = threading.Lock()
        self._download_lock = threading.Lock()
        self._download_response: _DownloadResponse | None = None
        self._partial_download_resumable = False
        self._preparation_status = ModelPreparationStatus(
            phase="ready" if self.model_ready() else "idle",
            expected_total_bytes=MODEL_ARCHIVE_EXPECTED_BYTES,
            message=(
                "Model is ready."
                if self.model_ready()
                else "Model download has not started."
            ),
        )

    def model_ready(self) -> bool:
        return self._repository.model_ready()

    def model_preparation_status(self) -> ModelPreparationStatus:
        with self._status_lock:
            status = self._preparation_status
        if not status.active and self.model_ready() and not status.ready:
            status = ModelPreparationStatus(
                phase="ready",
                expected_total_bytes=MODEL_ARCHIVE_EXPECTED_BYTES,
                message="Model is ready.",
            )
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
                if self.model_ready():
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
                    self._repository.verify_archive(archive_path)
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
                    self._repository.extract_archive(archive_path)
                    if not self.model_ready():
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
                    if self._model_cancel_event.is_set():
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

    def _close_download_response(self) -> None:
        with self._download_lock:
            response = self._download_response
            self._download_response = None
        if response is not None:
            try:
                response.close()
            except Exception:
                logger.debug("SenseVoice download response was already closed.", exc_info=True)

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
                self._repository.verify_archive(archive_path)
            except (OSError, tarfile.TarError):
                pass
            else:
                return
        if partial_path.is_file():
            try:
                self._repository.verify_archive(partial_path)
            except (OSError, tarfile.TarError):
                pass
            else:
                partial_path.replace(archive_path)
                return
        resumed_bytes = file_size_or_zero(partial_path)
        if resumed_bytes:
            validate_archive_size(partial_path)
            self._partial_download_resumable = True
        self._repository.require_storage_capacity(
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
        resumed_bytes = file_size_or_zero(partial_path)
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
                self._repository.require_storage_capacity(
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
                        chunk = response.read(MODEL_TRANSFER_CHUNK_BYTES)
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
                        self._repository.require_storage_capacity(
                            partial_path.parent,
                            len(chunk) + pending_after_write,
                            operation="write the next SenseVoice download block",
                        )
                        handle.write(chunk)
                        downloaded = next_downloaded
                        self._repository.require_storage_capacity(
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
        self._repository.verify_archive(partial_path)
        partial_path.replace(archive_path)
        self._partial_download_resumable = False

    def _raise_if_model_preparation_cancelled(self) -> None:
        if self._model_cancel_event.is_set():
            raise InterruptedError("SenseVoice model preparation was cancelled.")

    def _set_preparation_status(
        self,
        status: ModelPreparationStatus,
        on_status: Callable[[ModelPreparationStatus], None] | None,
    ) -> ModelPreparationStatus:
        if not status.expected_total_bytes:
            status = replace(
                status,
                expected_total_bytes=MODEL_ARCHIVE_EXPECTED_BYTES,
            )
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
        artifact_size = max(
            file_size_or_zero(partial_path),
            file_size_or_zero(archive_path),
        )
        status_total = self.model_preparation_status().total_bytes
        partial_resumable = self._partial_can_resume(partial_path)
        archive_retryable = (
            archive_path.is_file()
            and 0 < file_size_or_zero(archive_path)
            <= SENSEVOICE_STORAGE_POLICY.max_archive_bytes
        )
        return (
            artifact_size,
            max(artifact_size, status_total),
            partial_resumable or archive_retryable,
        )

    def _partial_can_resume(self, partial_path: Path) -> bool:
        size = file_size_or_zero(partial_path)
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
                self._repository.verify_archive(partial_path)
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

    def find_model_file(self) -> Path | None:
        return self._repository.find_model_file()

    def active_model_dir(self) -> Path | None:
        return self._repository.active_model_dir()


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
