from __future__ import annotations

import os
import subprocess
import threading


class SapiTTSProvider:
    provider_id = "sapi"
    available = os.name == "nt"

    def __init__(self, *, voice: str = "") -> None:
        self.voice = voice.strip()
        self._process: subprocess.Popen[str] | None = None
        self._lock = threading.Lock()
        self._stop_event = threading.Event()

    def start(self) -> None:
        with self._lock:
            self._stop_event.clear()

    def speak(self, text: str, *, style: str = "natural") -> None:
        if not self.available:
            raise RuntimeError("Windows SAPI TTS is only available on Windows.")

        message = text.strip()
        if not message:
            return

        rate = _sapi_rate_for_style(style)
        script = (
            "$inputText = [Console]::In.ReadToEnd(); "
            "$voice = New-Object -ComObject SAPI.SpVoice; "
            "$voiceName = [Environment]::GetEnvironmentVariable('LUMINA_LITE_SAPI_VOICE'); "
            "if ($voiceName) { "
            "$voices = $voice.GetVoices(); "
            "for ($i = 0; $i -lt $voices.Count; $i++) { "
            "$candidate = $voices.Item($i); "
            "if ($candidate.GetDescription() -eq $voiceName) { $voice.Voice = $candidate; break } "
            "} "
            "} "
            f"$voice.Rate = {rate}; "
            "$voice.Speak($inputText) | Out-Null"
        )
        environment = os.environ.copy()
        environment["LUMINA_LITE_SAPI_VOICE"] = self.voice
        with self._lock:
            if self._stop_event.is_set():
                return
            self._process = subprocess.Popen(
                ["powershell", "-NoProfile", "-Command", script],
                stdin=subprocess.PIPE,
                text=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                env=environment,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            process = self._process
        try:
            process.communicate(input=message)
            if process.returncode and not self._stop_event.is_set():
                raise RuntimeError("Windows SAPI TTS failed.")
        finally:
            with self._lock:
                if self._process is process:
                    self._process = None

    def stop(self) -> None:
        with self._lock:
            self._stop_event.set()
            process = self._process
        if process is not None and process.poll() is None:
            process.terminate()


def _sapi_rate_for_style(style: str) -> int:
    value = style.strip().lower()
    if value == "soft":
        return -2
    if value == "bright":
        return 2
    if value == "quiet":
        return -4
    return 0
