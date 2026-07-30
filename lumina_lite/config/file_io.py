from __future__ import annotations

from pathlib import Path

CONFIG_MAX_BYTES = 1024 * 1024


class ConfigFileTooLargeError(ValueError):
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        super().__init__(
            f"Configuration file exceeds the {CONFIG_MAX_BYTES}-byte limit: "
            f"{self.path}"
        )


def read_config_bytes(path: str | Path) -> bytes:
    """Read one complete config file without allocating beyond the size boundary."""

    source = Path(path)
    if source.stat().st_size > CONFIG_MAX_BYTES:
        raise ConfigFileTooLargeError(source)
    with source.open("rb") as config_file:
        payload = config_file.read(CONFIG_MAX_BYTES + 1)
    if len(payload) > CONFIG_MAX_BYTES:
        raise ConfigFileTooLargeError(source)
    return payload
