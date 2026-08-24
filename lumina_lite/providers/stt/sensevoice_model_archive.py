from __future__ import annotations

import hashlib
import os
import re
import shutil
import tarfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from lumina_lite.atomic_io import atomic_write_text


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


MODEL_URL = (
    "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/"
    "sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2025-09-09.tar.bz2"
)
MODEL_FOLDER = "sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2025-09-09"
MODEL_ARCHIVE_EXPECTED_BYTES = 165_783_878
_ACTIVE_MODEL_MARKER = "active-model.sha256"
_MODEL_VERSIONS_FOLDER = "versions"
_MIB = 1024 * 1024
MODEL_TRANSFER_CHUNK_BYTES = _MIB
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


class SenseVoiceModelRepository:
    """Owns verified model generations and the active-generation marker."""

    def __init__(
        self,
        model_dir: str | Path,
        *,
        cancel: Callable[[], None],
    ) -> None:
        self.model_dir = Path(model_dir)
        self._cancel = cancel

    def model_ready(self) -> bool:
        active_dir = self.active_model_dir()
        return (
            active_dir is not None
            and self.find_model_file() is not None
            and (active_dir / "tokens.txt").is_file()
        )

    def verify_archive(self, archive_path: Path) -> None:
        _validate_archive_size(archive_path)
        with tarfile.open(archive_path, "r:bz2") as archive:
            _required_model_archive_members(
                archive,
                archive_path=archive_path,
                cancel=self._cancel,
            )

    def extract_archive(self, archive_path: Path) -> None:
        archive_digest = self._archive_sha256(archive_path)
        versions_dir = self.model_dir / _MODEL_VERSIONS_FOLDER
        versions_dir.mkdir(parents=True, exist_ok=True)
        generation_dir = versions_dir / archive_digest
        if self._generation_ready(generation_dir):
            self._cancel()
            self._activate_model_generation(archive_digest)
            return

        installing_dir = versions_dir / f".installing-{archive_digest}"
        installing_dir.mkdir(parents=True, exist_ok=True)
        _validate_archive_size(archive_path)
        with tarfile.open(archive_path, "r:bz2") as archive:
            members = _required_model_archive_members(
                archive,
                archive_path=archive_path,
                cancel=self._cancel,
            )
            remaining_extraction_bytes = sum(
                member.size for member in members.values()
            )
            self.require_storage_capacity(
                installing_dir,
                remaining_extraction_bytes,
                operation="extract the SenseVoice model",
            )
            for output_name, member in members.items():
                self._cancel()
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
                        self._cancel()
                        chunk = source.read(MODEL_TRANSFER_CHUNK_BYTES)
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
                        pending_after_write = remaining_extraction_bytes - len(chunk)
                        self.require_storage_capacity(
                            installing_dir,
                            len(chunk) + pending_after_write,
                            operation=f"write SenseVoice {output_name}",
                        )
                        target.write(chunk)
                        written = next_written
                        remaining_extraction_bytes = pending_after_write
                        self.require_storage_capacity(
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
        self._cancel()
        if not self._generation_ready(installing_dir):
            raise RuntimeError("Extracted SenseVoice generation is incomplete.")
        if generation_dir.exists():
            archived_generation = versions_dir / (
                f".incomplete-{archive_digest}-{uuid4().hex}"
            )
            generation_dir.replace(archived_generation)
        installing_dir.replace(generation_dir)
        self._cancel()
        self._activate_model_generation(archive_digest)

    def find_model_file(self) -> Path | None:
        active_dir = self.active_model_dir()
        if active_dir is None:
            return None
        for name in ("model.int8.onnx", "model.onnx"):
            path = active_dir / name
            if path.is_file():
                return path
        return None

    def active_model_dir(self) -> Path | None:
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

    def require_storage_capacity(
        self,
        path: Path,
        pending_write_bytes: int,
        *,
        operation: str,
    ) -> None:
        self._cancel()
        required = max(0, pending_write_bytes) + SENSEVOICE_STORAGE_POLICY.min_free_bytes
        free = shutil.disk_usage(path).free
        if free < required:
            raise ModelStoragePolicyError(
                "insufficient_disk_space",
                f"SenseVoice cannot {operation}: {required} bytes must remain "
                f"available, but only {free} bytes are free.",
            )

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
                self._cancel()
                chunk = handle.read(MODEL_TRANSFER_CHUNK_BYTES)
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


def validate_archive_size(archive_path: Path) -> int:
    return _validate_archive_size(archive_path)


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
            "SenseVoice archive exceeds the "
            f"{SENSEVOICE_STORAGE_POLICY.max_archive_bytes}-byte limit.",
            artifact_path=archive_path,
        )
    return size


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
    model_name = "model.int8.onnx" if candidates["model.int8.onnx"] else "model.onnx"
    model_members = candidates[model_name]
    if len(token_members) != 1 or len(model_members) != 1:
        raise tarfile.ReadError(
            "SenseVoice archive must contain exactly one token file and one model file."
        )
    selected = {model_name: model_members[0], "tokens.txt": token_members[0]}
    if any(member.size <= 0 for member in selected.values()):
        raise tarfile.ReadError("SenseVoice archive contains an empty required model file.")
    return selected


def _required_member_size_limit(output_name: str) -> int:
    if output_name == "tokens.txt":
        return SENSEVOICE_STORAGE_POLICY.max_tokens_bytes
    return SENSEVOICE_STORAGE_POLICY.max_model_bytes


def _required_member_size_reason(output_name: str) -> str:
    return "tokens_file_too_large" if output_name == "tokens.txt" else "model_file_too_large"
