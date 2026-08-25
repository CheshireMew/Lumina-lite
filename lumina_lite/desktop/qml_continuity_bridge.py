from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timezone

from PySide6.QtCore import Property, QObject, Signal, Slot
from PySide6.QtWidgets import QFileDialog, QInputDialog

from lumina_lite.companion.runtime_contracts import DesktopRuntimePort
from lumina_lite.contracts.events import EventType, RuntimeEvent
from lumina_lite.desktop.qml_system_bridge import QmlSystemBridge
from lumina_lite.desktop.task_runner import DesktopTaskRunner, DesktopWorkLane


class QmlContinuityBridge(QObject):
    """QML adapter for continuity, workspace profiles, and data portability."""

    changed = Signal()
    busyChanged = Signal()

    def __init__(
        self,
        *,
        runtime: DesktopRuntimePort,
        system: QmlSystemBridge,
        task_runner: DesktopTaskRunner,
        send_message: Callable[[str], bool] | None = None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._runtime = runtime
        self._system = system
        self._task_runner = task_runner
        self._send_message = send_message or (lambda _message: False)
        self._continuity: dict[str, object] = {}
        self._workspaces: dict[str, object] = {}
        self._restore_preview: dict[str, object] = {}
        self._busy_tokens: set[str] = set()
        self.refresh()

    @Property("QVariantMap", notify=changed)  # type: ignore[arg-type]
    def continuitySnapshot(self) -> dict[str, object]:
        return dict(self._continuity)

    @Property("QVariantMap", notify=changed)  # type: ignore[arg-type]
    def workspaceProfilesSnapshot(self) -> dict[str, object]:
        return dict(self._workspaces)

    @Property("QVariantMap", notify=changed)  # type: ignore[arg-type]
    def restorePreview(self) -> dict[str, object]:
        return dict(self._restore_preview)

    @Property(bool, notify=busyChanged)
    def busy(self) -> bool:
        return bool(self._busy_tokens)

    @Slot()
    def refresh(self) -> None:
        self._start(
            "continuity-refresh",
            lambda: {
                "continuity": self._runtime.continuity_snapshot(),
                "workspaces": self._runtime.workspace_profiles_snapshot(),
            },
            self._finish_refresh,
        )

    @Slot("QVariantMap")
    def updateSettings(self, values: dict[str, object]) -> None:
        self._mutate(
            "continuity-settings",
            lambda: self._runtime.update_continuity_settings(dict(values)),
        )

    @Slot(str, str, str, str, str, str)
    def createCommitment(
        self,
        title: str,
        notes: str,
        due_at: str,
        remind_at: str,
        recurrence: str,
        kind: str,
    ) -> None:
        self._mutate(
            "commitment-create",
            lambda: self._runtime.create_commitment(
                title=title,
                notes=notes,
                due_at=_local_datetime_iso(due_at),
                remind_at=_local_datetime_iso(remind_at),
                recurrence=recurrence,
                kind=kind,
            ),
        )

    @Slot(str, str)
    def setCommitmentStatus(self, commitment_id: str, status: str) -> None:
        self._mutate(
            f"commitment-status:{commitment_id}",
            lambda: self._runtime.set_commitment_status(commitment_id, status),
        )

    @Slot(str, result=bool)
    def snoozeCommitment(self, commitment_id: str) -> bool:
        default_value = datetime.now().astimezone().replace(
            second=0,
            microsecond=0,
        ).strftime("%Y-%m-%d %H:%M")
        value, accepted = QInputDialog.getText(
            None,
            self._system.i18n.t("continuity.snooze"),
            self._system.i18n.t("continuity.snooze.prompt"),
            text=default_value,
        )
        if not accepted or not value.strip():
            return False
        self._mutate(
            f"commitment-snooze:{commitment_id}",
            lambda: self._runtime.update_commitment(
                commitment_id,
                {"remind_at": _local_datetime_iso(value)},
            ),
        )
        return True

    @Slot(str, str, result=bool)
    def runCommitmentWithAgent(self, commitment_id: str, title: str) -> bool:
        del commitment_id
        if str(self._runtime.config.agent.mode).strip().lower() != "agent":
            self._system.show_toast(
                "error",
                self._system.i18n.t("continuity.agent.disabled.title"),
                self._system.i18n.t("continuity.agent.disabled.detail"),
            )
            return False
        return self._send_message(
            self._system.i18n.t("continuity.agent.request", title=title)
        )

    @Slot(str, str)
    def setReviewStatus(self, review_id: str, status: str) -> None:
        self._mutate(
            f"review-status:{review_id}",
            lambda: self._runtime.set_continuity_review_status(review_id, status),
        )

    @Slot("QVariantMap")
    def createWorkspaceProfile(self, values: dict[str, object]) -> None:
        self._mutate(
            "workspace-profile-create",
            lambda: self._runtime.create_workspace_profile(dict(values)),
        )

    @Slot(str, "QVariantMap")
    def updateWorkspaceProfile(
        self,
        profile_id: str,
        changes: dict[str, object],
    ) -> None:
        self._mutate(
            f"workspace-profile-update:{profile_id}",
            lambda: self._runtime.update_workspace_profile(
                profile_id, dict(changes)
            ),
        )

    @Slot(str)
    def archiveWorkspaceProfile(self, profile_id: str) -> None:
        self._mutate(
            f"workspace-profile-archive:{profile_id}",
            lambda: self._runtime.archive_workspace_profile(profile_id),
        )

    @Slot(str)
    def activateWorkspaceProfile(self, profile_id: str) -> None:
        self._mutate(
            f"workspace-profile-activate:{profile_id}",
            lambda: self._runtime.activate_workspace_profile(profile_id),
        )

    @Slot(result=str)
    def chooseWorkspaceDirectory(self) -> str:
        return QFileDialog.getExistingDirectory(
            None,
            self._system.i18n.t("continuity.workspace.choose"),
            str(self._runtime.config.agent.workspace_root),
        )

    @Slot(bool, result=bool)
    def createDataBackup(self, include_credentials: bool = False) -> bool:
        default_path = (
            self._runtime.config.app.data_dir
            / "backups"
            / "lumina-backup.zip"
        )
        selected, _ = QFileDialog.getSaveFileName(
            None,
            self._system.i18n.t("continuity.backup.choose"),
            str(default_path),
            "ZIP (*.zip)",
        )
        if not selected:
            return False
        self._start(
            "data-backup",
            lambda: self._runtime.create_data_backup(
                selected,
                include_credentials=include_credentials,
            ),
            self._finish_backup,
        )
        return True

    @Slot(result=bool)
    def chooseRestoreBackup(self) -> bool:
        selected, _ = QFileDialog.getOpenFileName(
            None,
            self._system.i18n.t("continuity.restore.choose"),
            str(self._runtime.config.app.data_dir / "backups"),
            "ZIP (*.zip)",
        )
        if not selected:
            return False
        self._restore_preview = {}
        self.changed.emit()
        self._start(
            "data-restore-preview",
            lambda: self._runtime.preview_data_restore(selected),
            self._finish_restore_preview,
        )
        return True

    @Slot(result=bool)
    def restoreSelectedBackup(self) -> bool:
        path = str(self._restore_preview.get("path") or "")
        digest = str(self._restore_preview.get("manifest_digest") or "")
        if not path or not digest:
            return False
        self._start(
            "data-restore",
            lambda: self._runtime.restore_data_backup(
                path,
                expected_manifest_digest=digest,
            ),
            self._finish_restore,
            failed=lambda _error: self._system.windowAction("quit"),
        )
        return True

    @Slot()
    def clearRestorePreview(self) -> None:
        if self._restore_preview:
            self._restore_preview = {}
            self.changed.emit()

    def handle_event(self, event: RuntimeEvent) -> None:
        if event.type in {
            EventType.CONTINUITY_CHANGED,
            EventType.WORKSPACE_PROFILES_CHANGED,
        }:
            self.refresh()

    def handle_config_changed(self, sections: set[str]) -> None:
        if {"app", "agent", "ai"} & sections:
            self.refresh()

    def _mutate(self, token: str, work: object) -> None:
        self._start(token, work, lambda _result: self.refresh())

    def _start(
        self,
        token: str,
        work: object,
        complete: object,
        *,
        failed: object | None = None,
    ) -> None:
        if self._task_runner.is_running(token):
            return
        self._busy_tokens.add(token)
        self.busyChanged.emit()
        self._task_runner.start(
            token,
            work,
            complete,
            lane=DesktopWorkLane.IO,
            settled=lambda token=token: self._settled(token),
            failed=failed,
        )

    def _settled(self, token: str) -> None:
        self._busy_tokens.discard(token)
        self.busyChanged.emit()

    def _finish_refresh(self, result: object) -> None:
        payload = result if isinstance(result, dict) else {}
        continuity = payload.get("continuity")
        workspaces = payload.get("workspaces")
        self._continuity = dict(continuity) if isinstance(continuity, dict) else {}
        raw_commitments = self._continuity.get("commitments")
        if isinstance(raw_commitments, list):
            self._continuity["commitments"] = [
                {
                    **dict(item),
                    "due_display": _display_datetime(str(item.get("due_at") or "")),
                    "remind_display": _display_datetime(
                        str(item.get("remind_at") or "")
                    ),
                }
                for item in raw_commitments
                if isinstance(item, dict)
            ]
        self._workspaces = dict(workspaces) if isinstance(workspaces, dict) else {}
        self.changed.emit()

    def _finish_backup(self, result: object) -> None:
        payload = result if isinstance(result, dict) else {}
        path = str(payload.get("path") or "")
        self._system.show_toast(
            "success",
            self._system.i18n.t("continuity.backup.title"),
            self._system.i18n.t("continuity.backup.done", path=path),
        )

    def _finish_restore_preview(self, result: object) -> None:
        self._restore_preview = dict(result) if isinstance(result, dict) else {}
        self.changed.emit()

    def _finish_restore(self, result: object) -> None:
        payload = result if isinstance(result, dict) else {}
        count = int(payload.get("restored_count") or 0)
        self._system.show_toast(
            "success",
            self._system.i18n.t("continuity.restore.title"),
            self._system.i18n.t("continuity.restore.done", count=count),
        )
        self._system.windowAction("quit")


def _local_datetime_iso(value: str) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        try:
            parsed = datetime.strptime(text, "%Y-%m-%d %H:%M")
        except ValueError as exc:
            raise ValueError("invalid_local_datetime") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        parsed = parsed.astimezone()
    return parsed.astimezone(timezone.utc).isoformat()


def _display_datetime(value: str) -> str:
    if not value:
        return ""
    try:
        return datetime.fromisoformat(value).astimezone().strftime("%Y-%m-%d %H:%M")
    except ValueError:
        return value
