from __future__ import annotations


class NoneSTTProvider:
    provider_id = "none"
    available = False

    def transcribe(self, audio_path: str) -> str:
        raise RuntimeError("STT is disabled.")

    def transcribe_audio(self, audio_data) -> str:
        raise RuntimeError("STT is disabled.")
