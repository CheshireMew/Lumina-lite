from __future__ import annotations


class NoneSTTProvider:
    provider_id = "none"
    available = False
    unavailable_reason = ""
    model_ready = True

    def transcribe(self, audio_path: str) -> str:
        raise RuntimeError("STT is disabled.")

    def transcribe_audio(self, audio_data: object) -> str:
        raise RuntimeError("STT is disabled.")

    def start(self) -> None:
        return

    def stop(self) -> None:
        return
