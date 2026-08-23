"""Compatibility facade for Lumina Lite diagnostic services.

New code should import the owning module directly when it needs implementation
details.  This module keeps the stable application-facing diagnostic API.
"""

from __future__ import annotations

from lumina_lite.config_audit import (
    CONFIG_AUDIT_FIELD_MAX_CHARACTERS,
    CONFIG_AUDIT_FILE_MAX_BYTES,
    CONFIG_AUDIT_MAX_CHANGES,
    CONFIG_AUDIT_RECORD_MAX_BYTES,
    CONFIG_AUDIT_VALUE_MAX_CHARACTERS,
    ConfigAuditBoundaryError,
    append_config_audit,
    config_change_audit,
    config_revision,
)
from lumina_lite.diagnostic_bundle import (
    DIAGNOSTIC_FILE_MAX_BYTES,
    DIAGNOSTIC_FILE_MAX_COUNT,
    DIAGNOSTIC_OMISSION_DETAIL_LIMIT,
    DIAGNOSTIC_OMISSIONS_RESERVE_BYTES,
    DIAGNOSTIC_SCAN_MAX_ENTRIES,
    DIAGNOSTIC_TOTAL_MAX_BYTES,
    create_diagnostic_bundle,
)
from lumina_lite.diagnostic_redaction import (
    developer_json,
    redact_sensitive,
    redact_text_secrets,
)
from lumina_lite.runtime_diagnostics import (
    CRASH_LOG_FILE_NAME,
    GIT_METADATA_FILE_MAX_BYTES,
    LOG_DIRECTORY_NAME,
    LOG_FILE_BACKUP_COUNT,
    LOG_FILE_MAX_BYTES,
    LOG_FILE_NAME,
    configure_console_logging,
    configure_file_logging,
    install_global_exception_logging,
    log_file_path,
    log_runtime_event,
    runtime_environment_snapshot,
)

__all__ = [
    "CONFIG_AUDIT_FIELD_MAX_CHARACTERS",
    "CONFIG_AUDIT_FILE_MAX_BYTES",
    "CONFIG_AUDIT_MAX_CHANGES",
    "CONFIG_AUDIT_RECORD_MAX_BYTES",
    "CONFIG_AUDIT_VALUE_MAX_CHARACTERS",
    "CRASH_LOG_FILE_NAME",
    "ConfigAuditBoundaryError",
    "DIAGNOSTIC_FILE_MAX_BYTES",
    "DIAGNOSTIC_FILE_MAX_COUNT",
    "DIAGNOSTIC_OMISSION_DETAIL_LIMIT",
    "DIAGNOSTIC_OMISSIONS_RESERVE_BYTES",
    "DIAGNOSTIC_SCAN_MAX_ENTRIES",
    "DIAGNOSTIC_TOTAL_MAX_BYTES",
    "GIT_METADATA_FILE_MAX_BYTES",
    "LOG_DIRECTORY_NAME",
    "LOG_FILE_BACKUP_COUNT",
    "LOG_FILE_MAX_BYTES",
    "LOG_FILE_NAME",
    "append_config_audit",
    "config_change_audit",
    "config_revision",
    "configure_console_logging",
    "configure_file_logging",
    "create_diagnostic_bundle",
    "developer_json",
    "install_global_exception_logging",
    "log_file_path",
    "log_runtime_event",
    "redact_sensitive",
    "redact_text_secrets",
    "runtime_environment_snapshot",
]
