from __future__ import annotations


class NoneVisionProvider:
    provider_id = "none"
    available = False

    def describe_image(self, image_path: str) -> str:
        raise RuntimeError("Vision is disabled.")
