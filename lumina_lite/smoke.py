from __future__ import annotations

import os
from pathlib import Path

from lumina_lite.atomic_io import atomic_write_text
from lumina_lite.config.paths import CONFIG_PATH_ENV, application_root
from lumina_lite.smoke_flags import (
    SMOKE_DURATION_ENV,
    SMOKE_DURATION_MS,
)


def main() -> int:
    smoke_root = application_root() / "outputs" / "smoke"
    data_dir = smoke_root / "data"
    config_path = smoke_root / "lumina-lite.toml"
    smoke_root.mkdir(parents=True, exist_ok=True)
    atomic_write_text(config_path, _smoke_config(data_dir))

    os.environ[CONFIG_PATH_ENV] = str(config_path)
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    os.environ[SMOKE_DURATION_ENV] = SMOKE_DURATION_MS

    from lumina_lite.main import main as application_main

    return application_main()


def _smoke_config(data_dir: Path) -> str:
    normalized_data_dir = data_dir.resolve().as_posix().replace('"', '\\"')
    return (
        "[app]\n"
        f'data_dir = "{normalized_data_dir}"\n'
        "setup_completed = true\n\n"
        "[desktop]\n"
        "start_avatar_window = false\n"
        "start_control_window = true\n\n"
        "[agent]\n"
        'mode = "chat"\n\n'
        "[providers]\n"
        'tts = "none"\n'
        'stt = "none"\n'
    )


if __name__ == "__main__":
    raise SystemExit(main())
