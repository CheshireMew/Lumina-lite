from __future__ import annotations

import os
import subprocess


class SapiTTSProvider:
    provider_id = "sapi"
    available = os.name == "nt"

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
        subprocess.run(
            ["powershell", "-NoProfile", "-Command", script],
            input=message,
            text=True,
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
