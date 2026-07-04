from __future__ import annotations

import os
import subprocess
import threading


class SapiTTSProvider:
    provider_id = "sapi"
    available = os.name == "nt"

    def __init__(self) -> None:
        self._process: subprocess.Popen[str] | None = None
        self._lock = threading.Lock()

    def speak(self, text: str) -> None:
        if not self.available:
            raise RuntimeError("Windows SAPI TTS is only available on Windows.")

        message = text.strip()
        if not message:
            return

        script = (
            "$inputText = [Console]::In.ReadToEnd(); "
            "$voice = New-Object -ComObject SAPI.SpVoice; "
            "$voice.Speak($inputText) | Out-Null"
        )
        with self._lock:
            self._process = subprocess.Popen(
                ["powershell", "-NoProfile", "-Command", script],
                stdin=subprocess.PIPE,
                text=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            process = self._process
        try:
            process.communicate(input=message)
            if process.returncode:
                raise RuntimeError("Windows SAPI TTS failed.")
        finally:
            with self._lock:
                if self._process is process:
                    self._process = None

    def stop(self) -> None:
        with self._lock:
            process = self._process
        if process is not None and process.poll() is None:
            process.terminate()
