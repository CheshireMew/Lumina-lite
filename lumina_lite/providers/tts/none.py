from __future__ import annotations


class NoneTTSProvider:
    provider_id = "none"
    available = False

    def speak(self, text: str) -> None:
        return None

    def stop(self) -> None:
        return None
