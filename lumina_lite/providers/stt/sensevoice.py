from __future__ import annotations

import os
import re
import shutil
import subprocess
import tarfile
import urllib.request
from pathlib import Path

try:
    import numpy as np
except ModuleNotFoundError:  # pragma: no cover - optional runtime dependency.
    np = None  # type: ignore[assignment]

try:
    import sherpa_onnx
except ModuleNotFoundError:  # pragma: no cover - optional runtime dependency.
    sherpa_onnx = None  # type: ignore[assignment]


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
        self.recognizer = None
        self.active_provider = "none"

    @property
    def available(self) -> bool:
        return sherpa_onnx is not None and np is not None

    @property
    def unavailable_reason(self) -> str:
        missing: list[str] = []
        if np is None:
            missing.append("numpy")
        if sherpa_onnx is None:
            missing.append("sherpa-onnx")
        if missing:
            return "缺少 STT 依赖：" + ", ".join(missing)
        return ""

    @property
    def model_ready(self) -> bool:
        return self._find_model_file() is not None and (self.model_dir / "tokens.txt").exists()

    def transcribe(self, audio_path: str) -> str:
        if np is None:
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

    def transcribe_audio(self, audio_data) -> str:
        if not self.available:
            raise RuntimeError(self.unavailable_reason)
        self._ensure_initialized()
        audio_data = _prepare_audio_for_sensevoice(audio_data)
        if audio_data.size == 0:
            return ""
        stream = self.recognizer.create_stream()
        stream.accept_waveform(16000, audio_data)
        self.recognizer.decode_stream(stream)
        return _clean_sensevoice_text(stream.result.text.strip())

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
                self.recognizer = self._create_recognizer(model_path, tokens_path, "cpu")
                self.active_provider = "cpu"
            else:
                raise

    def _create_recognizer(self, model_path: Path, tokens_path: Path, provider: str):
        return sherpa_onnx.OfflineRecognizer.from_sense_voice(
            model=str(model_path),
            tokens=str(tokens_path),
            num_threads=2,
            use_itn=True,
            debug=False,
            provider=provider,
        )

    def _ensure_model_exists(self) -> None:
        if self._find_model_file() and (self.model_dir / "tokens.txt").exists():
            return
        self.model_dir.mkdir(parents=True, exist_ok=True)
        archive_path = self.model_dir / "model.tar.bz2"
        urllib.request.urlretrieve(MODEL_URL, archive_path)
        try:
            self._extract_archive(archive_path)
        finally:
            if archive_path.exists():
                archive_path.unlink()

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
        if sherpa_onnx is None:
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


def _prepare_audio_for_sensevoice(audio_data):
    if np is None:
        raise RuntimeError("numpy is required for SenseVoice audio preprocessing.")
    audio = np.asarray(audio_data, dtype=np.float32)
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
