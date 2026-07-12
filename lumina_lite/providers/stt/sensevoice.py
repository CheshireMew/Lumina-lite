from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
import tarfile
import threading
import urllib.request
from pathlib import Path
from typing import TYPE_CHECKING, Protocol, cast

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
    def read(self, amount: int = -1) -> bytes:
        ...

    def close(self) -> None:
        ...


MODEL_URL = (
    "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/"
    "sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2025-09-09.tar.bz2"
)
MODEL_FOLDER = "sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2025-09-09"


class SenseVoiceSTTProvider:
    provider_id = "sensevoice"

    def __init__(self, *, model_dir: str | Path, device: str = "auto") -> None:
        self.model_dir = Path(model_dir)
        self.device = device
        self.recognizer: _OfflineRecognizer | None = None
        self.active_provider = "none"
        self._stop_event = threading.Event()
        self._download_lock = threading.Lock()
        self._download_response: _DownloadResponse | None = None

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
        return self._find_model_file() is not None and (self.model_dir / "tokens.txt").exists()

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
        audio_data = _prepare_audio_for_sensevoice(audio_data)
        if audio_data.size == 0:
            return ""
        recognizer = self.recognizer
        if recognizer is None:
            raise RuntimeError("SenseVoice recognizer initialization failed.")
        stream = recognizer.create_stream()
        stream.accept_waveform(16000, audio_data)
        recognizer.decode_stream(stream)
        self._raise_if_stopped()
        return _clean_sensevoice_text(stream.result.text.strip())

    def start(self) -> None:
        self._stop_event.clear()

    def stop(self) -> None:
        self._stop_event.set()
        with self._download_lock:
            response = self._download_response
            self._download_response = None
        if response is not None:
            response.close()

    def _ensure_initialized(self) -> None:
        if self.recognizer is not None:
            return
        self._ensure_model_exists()
        model_path = self._find_model_file()
        tokens_path = self.model_dir / "tokens.txt"
        if not model_path or not tokens_path.exists():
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

    def _ensure_model_exists(self) -> None:
        if self._find_model_file() and (self.model_dir / "tokens.txt").exists():
            return
        self.model_dir.mkdir(parents=True, exist_ok=True)
        archive_path = self.model_dir / "model.tar.bz2"
        partial_path = archive_path.with_suffix(archive_path.suffix + ".part")
        try:
            with urllib.request.urlopen(MODEL_URL, timeout=30) as response:
                with self._download_lock:
                    self._download_response = response
                with partial_path.open("wb") as handle:
                    while chunk := response.read(1024 * 1024):
                        self._raise_if_stopped()
                        handle.write(chunk)
            partial_path.replace(archive_path)
            self._raise_if_stopped()
            self._extract_archive(archive_path)
        finally:
            with self._download_lock:
                self._download_response = None
            if partial_path.exists():
                partial_path.unlink()
            if archive_path.exists():
                archive_path.unlink()

    def _raise_if_stopped(self) -> None:
        if self._stop_event.is_set():
            raise InterruptedError("SenseVoice operation was cancelled.")

    def _extract_archive(self, archive_path: Path) -> None:
        with tarfile.open(archive_path, "r:bz2") as archive:
            for member in archive.getmembers():
                target = self.model_dir / member.name
                if not _is_safe_path(self.model_dir, target):
                    continue
                archive.extract(member, self.model_dir)
        nested = self.model_dir / MODEL_FOLDER
        if nested.exists():
            for item in nested.iterdir():
                target = self.model_dir / item.name
                if target.exists():
                    if target.is_dir():
                        shutil.rmtree(target)
                    else:
                        target.unlink()
                shutil.move(str(item), str(target))
            nested.rmdir()

    def _find_model_file(self) -> Path | None:
        for name in ("model.int8.onnx", "model.onnx"):
            path = self.model_dir / name
            if path.exists():
                return path
        return None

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
        if not shutil.which("nvidia-smi"):
            return False
        result = subprocess.run(
            ["nvidia-smi", "-L"],
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
        return result.returncode == 0 and bool(result.stdout.strip())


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


def _is_safe_path(base: Path, target: Path) -> bool:
    base_resolved = base.resolve()
    target_resolved = target.resolve()
    try:
        target_resolved.relative_to(base_resolved)
        return True
    except ValueError:
        return False
