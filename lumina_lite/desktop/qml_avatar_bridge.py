from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import Property, QObject, QUrl, Signal, Slot
from PySide6.QtWidgets import QFileDialog

from lumina_lite.avatar.registry import AvatarResolution
from lumina_lite.companion.runtime_contracts import AvatarRuntimePort
from lumina_lite.contracts.events import EventType, RuntimeEvent
from lumina_lite.desktop.avatar_playback import AvatarPlaybackController
from lumina_lite.desktop.avatar_presentation_controller import (
    MAX_AVATAR_VIEW_STATE_BYTES,
    AvatarPresentationController,
)
from lumina_lite.desktop.qml_system_bridge import QmlSystemBridge
from lumina_lite.desktop.task_runner import DesktopTaskRunner, DesktopWorkLane


class QmlAvatarBridge(QObject):
    frameChanged = Signal()
    metadataChanged = Signal()
    viewStateChanged = Signal()
    importChanged = Signal()

    def __init__(
        self,
        *,
        runtime: AvatarRuntimePort,
        playback: AvatarPlaybackController,
        system: QmlSystemBridge,
        turn_running: Callable[[], bool],
        task_runner: DesktopTaskRunner | None = None,
        avatar_resolution: AvatarResolution | None = None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._playback = playback
        self._runtime = runtime
        self._system = system
        self._turn_running = turn_running
        self._task_runner = task_runner or DesktopTaskRunner(
            lambda error: system.show_toast(
                "error", system.i18n.t("common.error"), error
            )
        )
        self._import_preview: dict[str, object] = {}
        self._avatar = AvatarPresentationController(
            runtime=runtime,
            playback=playback,
            emit_frame_changed=self.frameChanged.emit,
            emit_metadata_changed=self.metadataChanged.emit,
            emit_view_state_changed=self._handle_view_state_changed,
            avatar_resolution=avatar_resolution,
        )

    @Property(str, notify=metadataChanged)
    def characterName(self) -> str:
        return self.character_name

    @property
    def character_name(self) -> str:
        return self._playback.display_name

    @Property(str, notify=frameChanged)
    def avatarSource(self) -> str:
        return self._avatar.source

    @Property(str, notify=metadataChanged)
    def avatarMotion(self) -> str:
        return self._avatar.motion

    @Property(str, notify=metadataChanged)
    def avatarMotionLabel(self) -> str:
        motion = self._avatar.motion
        translation_key = {
            "idle": "motion.state.idle",
            "speaking": "motion.state.speaking",
            "listening": "motion.state.listening",
            "thinking": "motion.state.thinking",
            "happy": "motion.state.happy",
            "sad": "motion.state.sad",
            "sleepy": "motion.state.sleepy",
            "wave": "motion.state.wave",
        }.get(motion)
        if translation_key is not None:
            return self._system.i18n.t(translation_key)
        for option in self._avatar.motion_options():
            if option.get("value") == motion:
                return str(option.get("label") or motion)
        return motion.replace("_", " ").strip().title()

    @Property("QVariantList", notify=metadataChanged)  # type: ignore[arg-type]
    def motionOptions(self) -> list[dict[str, str]]:
        options = self._avatar.motion_options()
        translations = {
            "idle": "motion.state.idle",
            "speaking": "motion.state.speaking",
            "listening": "motion.state.listening",
            "thinking": "motion.state.thinking",
            "happy": "motion.state.happy",
            "sad": "motion.state.sad",
            "sleepy": "motion.state.sleepy",
            "wave": "motion.state.wave",
        }
        return [
            {
                **option,
                "label": self._system.i18n.t(translations[str(option["value"])])
                if str(option.get("value") or "") in translations
                else str(option.get("label") or option.get("value") or ""),
            }
            for option in options
        ]

    @Property(float, notify=frameChanged)
    def avatarAnchorX(self) -> float:
        return self._avatar.anchor_x

    @Property(float, notify=frameChanged)
    def avatarAnchorY(self) -> float:
        return self._avatar.anchor_y

    @Property(bool, notify=viewStateChanged)
    def avatarViewRecoveryRequired(self) -> bool:
        return self._avatar.view_state_recovery_available

    @Property(bool, notify=viewStateChanged)
    def avatarViewStateAttentionRequired(self) -> bool:
        return self._avatar.view_state_attention_required

    @Property(str, notify=viewStateChanged)
    def avatarViewStateError(self) -> str:
        return self._avatar_view_state_error_text()

    def _avatar_view_state_error_text(self) -> str:
        reason = self._avatar.view_state_error
        if not reason:
            return ""
        key = {
            "corrupt": "main.avatar_view_state.corrupt",
            "corrupt_unarchived": "main.avatar_view_state.corrupt_unarchived",
            "unreadable": "main.avatar_view_state.unreadable",
            "unwritable": "main.avatar_view_state.unwritable",
            "source_too_large": "main.avatar_view_state.source_too_large",
            "source_too_large_unarchived": (
                "main.avatar_view_state.source_too_large_unarchived"
            ),
        }.get(reason, "main.avatar_view_state.unreadable")
        return self._system.i18n.t(
            key,
            path=self._avatar.view_state_recovery_path,
            limit=f"{MAX_AVATAR_VIEW_STATE_BYTES // 1024} KB",
        )

    @Property(str, notify=viewStateChanged)
    def avatarViewRecoveryPath(self) -> str:
        return self._avatar.view_state_recovery_path

    @Property(bool, notify=metadataChanged)
    def avatarSelectionRecoveryRequired(self) -> bool:
        return self._avatar.avatar_resolution.recovered

    @Property(str, notify=metadataChanged)
    def avatarSelectionRecoveryText(self) -> str:
        resolution = self._avatar.avatar_resolution
        if not resolution.recovered:
            return ""
        known_reasons = {
            "invalid_avatar_id",
            "path_escape",
            "not_registered",
            "unreadable",
            "invalid_manifest",
            "avatar_id_mismatch",
            "no_renderable_asset",
            "asset_limit_exceeded",
            "invalid_image_asset",
        }
        reason_code = (
            resolution.recovery_reason
            if resolution.recovery_reason in known_reasons
            else "unknown"
        )
        reason = self._system.i18n.t(
            "main.avatar_selection_recovery.reason."
            f"{reason_code}"
        )
        active = (
            resolution.display_name
            if resolution.active_avatar_id
            else self._system.i18n.t(
                "main.avatar_selection_recovery.placeholder"
            )
        )
        return self._system.i18n.t(
            "main.avatar_selection_recovery.detail",
            requested=resolution.requested_avatar_id,
            reason=reason,
            active=active,
        )

    @Property("QVariantMap", notify=importChanged)  # type: ignore[arg-type]
    def avatarImportPreview(self) -> dict[str, object]:
        return dict(self._import_preview)

    @Property(bool, notify=importChanged)
    def avatarImportBusy(self) -> bool:
        return self._task_runner.is_running("avatar-import-preview") or self._task_runner.is_running("avatar-import")

    @Slot(result=bool)
    def chooseAvatarPackage(self) -> bool:
        source = QFileDialog.getExistingDirectory(
            None,
            self._system.i18n.t("avatar.import.choose"),
        )
        if not source or self.avatarImportBusy:
            return False
        self._import_preview = {}
        self.importChanged.emit()
        self._task_runner.start(
            "avatar-import-preview",
            lambda: self._runtime.preview_avatar_import(source),
            self._finish_import_preview,
            lane=DesktopWorkLane.IO,
            settled=self.importChanged.emit,
        )
        self.importChanged.emit()
        return True

    @Slot(result=bool)
    def confirmAvatarImport(self) -> bool:
        source = str(self._import_preview.get("source_dir") or "")
        if not source or self.avatarImportBusy:
            return False
        mapping = self._import_preview.get("affect_mapping")
        affect_mapping = dict(mapping) if isinstance(mapping, dict) else {}
        self._task_runner.start(
            "avatar-import",
            lambda: self._runtime.import_avatar_package(source, affect_mapping),
            self._finish_avatar_import,
            lane=DesktopWorkLane.IO,
            settled=self.importChanged.emit,
        )
        self.importChanged.emit()
        return True

    def _finish_import_preview(self, result: object) -> None:
        self._import_preview = dict(result) if isinstance(result, dict) else {}
        raw_motions = self._import_preview.get("motions")
        if isinstance(raw_motions, (list, tuple)):
            self._import_preview["motions"] = [
                {
                    **dict(item),
                    "preview_url": QUrl.fromLocalFile(
                        str(item.get("preview_path") or "")
                    ).toString()
                    if str(item.get("preview_path") or "")
                    else "",
                }
                for item in raw_motions
                if isinstance(item, dict)
            ]
        self.importChanged.emit()

    @Slot(str, str, result=bool)
    def setAvatarImportAffectMotion(self, affect: str, motion: str) -> bool:
        raw_motions = self._import_preview.get("motions")
        motion_names = {
            str(item.get("name") or "")
            for item in raw_motions
            if isinstance(item, dict)
        } if isinstance(raw_motions, list) else set()
        normalized_affect = str(affect or "").strip().lower()
        normalized_motion = str(motion or "").strip()
        if normalized_affect not in {
            "neutral", "happy", "sad", "sleepy", "thinking", "listening", "serious"
        } or normalized_motion not in motion_names:
            return False
        raw_mapping = self._import_preview.get("affect_mapping")
        mapping = dict(raw_mapping) if isinstance(raw_mapping, dict) else {}
        mapping[normalized_affect] = normalized_motion
        self._import_preview["affect_mapping"] = mapping
        self.importChanged.emit()
        return True

    def _finish_avatar_import(self, result: object) -> None:
        payload = dict(result) if isinstance(result, dict) else {}
        display_name = str(payload.get("display_name") or "")
        self._import_preview = {}
        self.importChanged.emit()
        self._system.show_toast(
            "success",
            self._system.i18n.t("avatar.import.title"),
            self._system.i18n.t("avatar.import.done", name=display_name),
        )

    @Slot(str)
    def playMotion(self, motion: str) -> None:
        self._avatar.play_motion(motion, turn_running=self._turn_running())

    @Slot(float, float, float, result=bool)
    def saveAvatarView(self, offset_x: float, offset_y: float, scale: float) -> bool:
        return self._avatar.save_view(offset_x, offset_y, scale)

    @Slot(float, float, float, result=bool)
    def recoverAvatarViewState(
        self,
        offset_x: float,
        offset_y: float,
        scale: float,
    ) -> bool:
        recovered = self._avatar.recover_view_state(offset_x, offset_y, scale)
        if recovered:
            self._system.show_toast(
                "success",
                self._system.i18n.t("main.avatar_view_state.title"),
                self._system.i18n.t("main.avatar_view_state.recovered"),
            )
        return recovered

    @Slot(result="QVariantMap")
    def avatarView(self) -> dict[str, float]:
        return self._avatar.view()

    def handle_event(self, event: RuntimeEvent) -> None:
        if event.type is EventType.TURN_STARTED:
            self._avatar.reset_preview_motion()

    def handle_config_changed(self, sections: set[str]) -> None:
        if "app" in sections:
            self._avatar.update_data_dir()
        if "companion" in sections:
            self._avatar.activate_configured_avatar()
        if {"app", "companion"} & sections:
            self.metadataChanged.emit()

    def _handle_view_state_changed(self) -> None:
        self.viewStateChanged.emit()
        if self._avatar.view_state_error:
            self._system.show_toast(
                (
                    "success"
                    if self._avatar.view_state_error == "source_too_large"
                    else "error"
                ),
                self._system.i18n.t("main.avatar_view_state.title"),
                self._avatar_view_state_error_text(),
            )
