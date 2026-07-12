from __future__ import annotations

from pathlib import Path

from lumina_lite.config.models import AppConfig
from lumina_lite.desktop.i18n import Translator


def config_recovery_text(config: AppConfig, tr: Translator) -> str:
    recovery = config.config_recovery
    reason_text = tr.t(
        {
            "damaged_toml": "main.config_recovery.reason.damaged_toml",
            "read_error": "main.config_recovery.reason.read_error",
            "invalid_root": "main.config_recovery.reason.invalid_root",
            "invalid_fields": "main.config_recovery.reason.invalid_fields",
        }.get(recovery.reason, "main.config_recovery.reason.unknown")
    )
    lines = [tr.t("main.config_recovery.detail", reason=reason_text)]
    if recovery.source_path:
        lines.append(tr.t("main.config_recovery.path", path=recovery.source_path))
    if recovery.invalid_fields:
        lines.append(
            tr.t(
                "main.config_recovery.sections",
                sections=", ".join(recovery.invalid_fields),
            )
        )
    return "\n".join(lines)


def config_recovery_location(config: AppConfig) -> Path | None:
    source_path = config.config_recovery.source_path.strip()
    if not source_path:
        return None
    path = Path(source_path).expanduser()
    if not path.is_absolute():
        path = path.resolve()
    return path.parent if path.suffix else path
