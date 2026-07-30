from __future__ import annotations

from pathlib import Path

from lumina_lite.config.models import AppConfig
from lumina_lite.desktop.i18n import Translator


def config_recovery_text(config: AppConfig, tr: Translator) -> str:
    recovery = config.config_recovery
    return format_config_recovery_text(
        reason=recovery.reason,
        source_path=recovery.source_path,
        invalid_fields=recovery.invalid_fields,
        tr=tr,
    )


def format_config_recovery_text(
    *,
    reason: str,
    source_path: str,
    invalid_fields: tuple[str, ...] | list[str],
    tr: Translator,
    include_title: bool = False,
) -> str:
    reason_text = tr.t(
        {
            "damaged_toml": "main.config_recovery.reason.damaged_toml",
            "read_error": "main.config_recovery.reason.read_error",
            "invalid_root": "main.config_recovery.reason.invalid_root",
            "invalid_fields": "main.config_recovery.reason.invalid_fields",
            "config_too_large": "main.config_recovery.reason.config_too_large",
        }.get(reason, "main.config_recovery.reason.unknown")
    )
    lines = [tr.t("main.config_recovery.detail", reason=reason_text)]
    if include_title:
        lines.insert(0, tr.t("main.config_recovery.title"))
    if source_path:
        lines.append(tr.t("main.config_recovery.path", path=source_path))
    if invalid_fields:
        lines.append(
            tr.t(
                "main.config_recovery.sections",
                sections=", ".join(invalid_fields),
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
