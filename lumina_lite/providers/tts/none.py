from __future__ import annotations


class NoneTTSProvider:
    provider_id = "none"
    available = False

    def start(self) -> None:
        return None

    def speak(self, text: str, *, style: str = "natural") -> None:
        return None

    def stop(self) -> None:
        return None
