from __future__ import annotations

from uuid import uuid4

from PySide6.QtCore import (
    QEasingCurve,
    QObject,
    QPoint,
    QPropertyAnimation,
    QRunnable,
    Qt,
    QThreadPool,
    Signal,
    Slot,
)
from PySide6.QtGui import QFont, QShowEvent
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from lumina_lite.config.ai_connections import (
    connection_supports_agent,
    connection_templates,
    get_connection_template,
)
from lumina_lite.config.connection_test import ConnectionTestResult, test_openai_chat_connection
from lumina_lite.config.models import AiConnectionProfile, AppConfig
from lumina_lite.desktop.i18n import translator


class _ConnectionTestSignals(QObject):
    completed = Signal(str, object)


class _ConnectionTestTask(QRunnable):
    def __init__(self, *, token: str, endpoint: str, api_key: str, model: str) -> None:
        super().__init__()
        self.token = token
        self.endpoint = endpoint
        self.api_key = api_key
        self.model = model
        self.signals = _ConnectionTestSignals()

    @Slot()
    def run(self) -> None:
        try:
            result = test_openai_chat_connection(
                endpoint=self.endpoint,
                api_key=self.api_key,
                model=self.model,
            )
        except Exception as exc:
            result = ConnectionTestResult(False, endpoint=self.endpoint, reason=str(exc))
        self.signals.completed.emit(self.token, result)


class AiConnectionsDialog(QDialog):
    settings_saved = Signal(dict)

    def __init__(
        self,
        *,
        config: AppConfig,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._config = config
        self._i18n = translator(config.app.language)
        self._profiles = {profile.profile_id: profile for profile in config.ai.profiles}
        self._connection_test_token = ""
        self._connection_test_task: _ConnectionTestTask | None = None
        self._opening_animation_started = False
        self._opening_animations: list[QPropertyAnimation] = []
        self.setWindowTitle(self._i18n.t("connections.title"))
        self.setFont(_dialog_font())
        self._build_ui()
        self._apply_readable_font()
        self._fit_to_parent()

    def _apply_readable_font(self) -> None:
        for widget in self.findChildren(QWidget):
            font = _dialog_font()
            if widget.objectName() == "title":
                font.setPointSizeF(18.0)
                font.setWeight(QFont.Weight.Bold)
            elif widget.objectName() in {"subtitle", "sectionTitle", "plainButton", "saveButton"}:
                font.setWeight(QFont.Weight.Bold)
            widget.setFont(font)

    def _build_ui(self) -> None:
        self.setStyleSheet(
            """
            QDialog {
                background: qlineargradient(x1:0, y1:0, x2:1, y2:1,
                    stop:0 rgba(255, 255, 255, 235), stop:1 rgba(248, 250, 252, 245));
                color: #1f2937;
            }
            QFrame#header {
                background: rgba(236, 72, 153, 20);
                border-bottom: 1px solid rgba(255, 255, 255, 140);
            }
            QFrame#headerIcon {
                background: white;
                border-radius: 14px;
            }
            QLabel#title {
                color: #1f2937;
            }
            QLabel#subtitle {
                color: #475569;
            }
            QFrame#card {
                background: rgba(255, 255, 255, 155);
                border: 1px solid rgba(255, 255, 255, 150);
                border-radius: 18px;
            }
            QScrollArea {
                background: transparent;
                border: none;
            }
            QScrollArea > QWidget > QWidget {
                background: transparent;
            }
            QScrollBar:vertical {
                background: transparent;
                width: 7px;
                margin: 8px 0 8px 0;
            }
            QScrollBar::handle:vertical {
                background: rgba(0, 0, 0, 35);
                border-radius: 3px;
            }
            QScrollBar::add-line:vertical,
            QScrollBar::sub-line:vertical {
                height: 0;
            }
            QLabel#sectionTitle {
                color: #ec4899;
            }
            QLineEdit, QComboBox {
                min-height: 34px;
                border-radius: 12px;
                border: 1px solid rgba(236, 72, 153, 55);
                background: rgba(255, 255, 255, 180);
                padding: 4px 10px;
                color: #1f2937;
            }
            QComboBox {
                padding-right: 34px;
            }
            QComboBox::drop-down {
                subcontrol-origin: padding;
                subcontrol-position: top right;
                width: 32px;
                border: none;
                border-top-right-radius: 12px;
                border-bottom-right-radius: 12px;
                background: transparent;
            }
            QComboBox::down-arrow {
                width: 10px;
                height: 10px;
            }
            QPushButton#plainButton {
                min-height: 38px;
                padding: 0 20px;
                border-radius: 13px;
                border: 1px solid rgba(0, 0, 0, 18);
                background: rgba(255, 255, 255, 210);
                color: #475569;
            }
            QPushButton#saveButton {
                min-height: 38px;
                padding: 0 22px;
                border-radius: 13px;
                border: none;
                color: white;
                background: qlineargradient(x1:0, y1:0, x2:1, y2:1,
                    stop:0 #ec4899, stop:1 #8b5cf6);
            }
            """
        )
        tr = self._i18n.t
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        header = QFrame()
        header.setObjectName("header")
        header_layout = QHBoxLayout(header)
        header_layout.setContentsMargins(24, 18, 24, 18)
        header_layout.setSpacing(12)
        icon = QFrame()
        icon.setObjectName("headerIcon")
        icon.setFixedSize(38, 38)
        title_stack = QVBoxLayout()
        title_stack.setSpacing(2)
        title = QLabel(tr("connections.title"))
        title.setObjectName("title")
        subtitle = QLabel(tr("connections.subtitle"))
        subtitle.setObjectName("subtitle")
        title_stack.addWidget(title)
        title_stack.addWidget(subtitle)
        header_layout.addWidget(icon)
        header_layout.addLayout(title_stack)
        header_layout.addStretch(1)
        root.addWidget(header)

        scroll_area = QScrollArea()
        scroll_area.setWidgetResizable(True)
        scroll_area.setFrameShape(QFrame.Shape.NoFrame)
        scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        body_widget = QWidget()
        body = QVBoxLayout(body_widget)
        body.setContentsMargins(24, 22, 24, 22)
        body.setSpacing(14)
        scroll_area.setWidget(body_widget)
        root.addWidget(scroll_area, 1)

        assignment_card = _card()
        assignment_layout = QFormLayout(assignment_card)
        assignment_layout.addRow(_section(tr("connections.assignments")), QLabel(""))
        self.chat_connection = QComboBox()
        self.agent_connection = QComboBox()
        assignment_layout.addRow(tr("connections.chat_connection"), self.chat_connection)
        assignment_layout.addRow(tr("connections.agent_connection"), self.agent_connection)
        assignment_layout.addRow(
            tr("connections.assignment_note"),
            _wrap_label(tr("connections.assignment_note.detail")),
        )
        body.addWidget(assignment_card)

        profile_card = _card()
        profile_layout = QVBoxLayout(profile_card)
        profile_layout.setContentsMargins(16, 14, 16, 16)
        profile_layout.setSpacing(12)
        profile_layout.addWidget(_section(tr("connections.profiles")))
        source_form = QFormLayout()
        self.profile_source = QComboBox()
        source_form.addRow(tr("connections.connection_source"), self.profile_source)
        profile_layout.addLayout(source_form)

        editor_form = QFormLayout()
        self.profile_name = QLineEdit()
        self.profile_api_key = QLineEdit()
        self.profile_api_key.setEchoMode(QLineEdit.EchoMode.Password)
        self.profile_chat_endpoint = QLineEdit()
        self.profile_chat_model = QLineEdit()
        self.profile_claude_base_url = QLineEdit()
        self.profile_claude_model = QLineEdit()
        self.profile_claude_heavy_model = QLineEdit()
        self.profile_claude_balanced_model = QLineEdit()
        self.profile_claude_light_model = QLineEdit()
        self.profile_claude_subagent_model = QLineEdit()
        self.profile_claude_effort_level = QLineEdit()
        self.profile_codex_base_url = QLineEdit()
        self.profile_codex_model = QLineEdit()
        self.profile_source.currentIndexChanged.connect(self._load_selected_connection)
        editor_form.addRow(tr("connections.connection_name"), self.profile_name)
        editor_form.addRow(tr("connections.api_key"), self.profile_api_key)
        editor_form.addRow(tr("connections.chat_endpoint"), self.profile_chat_endpoint)
        editor_form.addRow(tr("connections.chat_model"), self.profile_chat_model)
        editor_form.addRow(tr("connections.claude_base_url"), self.profile_claude_base_url)
        editor_form.addRow(tr("connections.claude_model"), self.profile_claude_model)
        editor_form.addRow(tr("connections.claude_heavy_model"), self.profile_claude_heavy_model)
        editor_form.addRow(tr("connections.claude_balanced_model"), self.profile_claude_balanced_model)
        editor_form.addRow(tr("connections.claude_light_model"), self.profile_claude_light_model)
        editor_form.addRow(tr("connections.claude_subagent_model"), self.profile_claude_subagent_model)
        editor_form.addRow(tr("connections.claude_effort_level"), self.profile_claude_effort_level)
        editor_form.addRow(tr("connections.codex_base_url"), self.profile_codex_base_url)
        editor_form.addRow(tr("connections.codex_model"), self.profile_codex_model)
        profile_layout.addLayout(editor_form)

        profile_actions = QHBoxLayout()
        new_profile = QPushButton(tr("connections.new_connection"))
        save_profile = QPushButton(tr("connections.save_connection"))
        duplicate_profile = QPushButton(tr("connections.duplicate_connection"))
        delete_profile = QPushButton(tr("connections.delete_connection"))
        self.test_chat_button = QPushButton(tr("connections.test_chat"))
        for button in (new_profile, save_profile, duplicate_profile, delete_profile, self.test_chat_button):
            button.setObjectName("plainButton")
            profile_actions.addWidget(button)
        new_profile.clicked.connect(self._new_connection)
        save_profile.clicked.connect(self._save_connection)
        duplicate_profile.clicked.connect(self._duplicate_connection)
        delete_profile.clicked.connect(self._delete_connection)
        self.test_chat_button.clicked.connect(self._test_chat_connection)
        profile_layout.addLayout(profile_actions)
        self.connection_test_status = _wrap_label("")
        self.connection_test_status.setObjectName("connectionTestStatus")
        self.connection_test_status.hide()
        profile_layout.addWidget(self.connection_test_status)
        body.addWidget(profile_card)

        footer = QHBoxLayout()
        footer.setContentsMargins(24, 0, 24, 22)
        footer.addStretch(1)
        cancel = QPushButton(tr("common.cancel"))
        cancel.setObjectName("plainButton")
        cancel.clicked.connect(self.reject)
        save = QPushButton(tr("connections.save"))
        save.setObjectName("saveButton")
        save.clicked.connect(self._save)
        footer.addWidget(cancel)
        footer.addWidget(save)
        root.addLayout(footer)
        self._refresh_profile_source(self._config.ai.chat_connection_id)
        self._refresh_assignments()

    def _fit_to_parent(self) -> None:
        parent = self.parentWidget()
        if parent:
            base = parent.size()
            width = min(760, max(560, int(base.width() * 0.82)))
            height = min(560, max(460, int(base.height() * 0.86)))
            self.resize(width, height)
            self.setMaximumSize(max(width, 560), max(height, 460))
            return
        self.resize(760, 560)
        self.setMaximumSize(820, 620)

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        if self._opening_animation_started:
            return
        self._opening_animation_started = True
        target_pos = self._position_inside_parent()
        self.setWindowOpacity(0.0)
        self.move(target_pos + QPoint(0, 20))
        opacity_animation = QPropertyAnimation(self, b"windowOpacity", self)
        opacity_animation.setDuration(300)
        opacity_animation.setStartValue(0.0)
        opacity_animation.setEndValue(1.0)
        opacity_animation.setEasingCurve(QEasingCurve.Type.OutBack)
        position_animation = QPropertyAnimation(self, b"pos", self)
        position_animation.setDuration(300)
        position_animation.setStartValue(target_pos + QPoint(0, 20))
        position_animation.setEndValue(target_pos)
        position_animation.setEasingCurve(QEasingCurve.Type.OutBack)
        self._opening_animations = [opacity_animation, position_animation]
        opacity_animation.start()
        position_animation.start()

    def _position_inside_parent(self) -> QPoint:
        parent = self.parentWidget()
        if parent is None:
            return self.pos()
        top_left = parent.mapToGlobal(parent.rect().topLeft())
        bottom_right = parent.mapToGlobal(parent.rect().bottomRight())
        margin = 16
        x = top_left.x() + (parent.width() - self.width()) // 2
        y = top_left.y() + (parent.height() - self.height()) // 2
        min_x = top_left.x() + margin
        min_y = top_left.y() + margin
        max_x = bottom_right.x() - self.width() - margin
        max_y = bottom_right.y() - self.height() - margin
        return QPoint(max(min_x, min(x, max_x)), max(min_y, min(y, max_y)))

    def _refresh_profile_source(self, selected_id: str = "") -> None:
        self.profile_source.blockSignals(True)
        self.profile_source.clear()
        for template in connection_templates():
            self.profile_source.addItem(f"{self._i18n.t('connections.template')} · {template.name}", template.connection_id)
        for profile in self._profiles.values():
            self.profile_source.addItem(f"{self._i18n.t('connections.my_connection')} · {profile.name}", profile.profile_id)
        index = self.profile_source.findData(selected_id)
        self.profile_source.setCurrentIndex(max(0, index))
        self.profile_source.blockSignals(False)
        self._load_selected_connection()

    def _refresh_assignments(self) -> None:
        chat_id = str(self.chat_connection.currentData() or self._config.ai.chat_connection_id)
        agent_id = str(self.agent_connection.currentData() or self._config.ai.agent_connection_id)
        self.chat_connection.clear()
        self.agent_connection.clear()
        for template_id in ("pollinations", "echo"):
            template = get_connection_template(template_id)
            if template is not None:
                self.chat_connection.addItem(template.name, template.connection_id)
        self.agent_connection.addItem(self._i18n.t("settings.agent_connection.none"), "")
        for profile in self._profiles.values():
            if profile.chat_endpoint and profile.chat_model:
                self.chat_connection.addItem(profile.name, profile.profile_id)
            if connection_supports_agent(profile, self._config.agent.engine):
                self.agent_connection.addItem(profile.name, profile.profile_id)
        self.chat_connection.setCurrentIndex(max(0, self.chat_connection.findData(chat_id)))
        self.agent_connection.setCurrentIndex(max(0, self.agent_connection.findData(agent_id)))

    def _selected_connection(self) -> AiConnectionProfile | None:
        connection_id = str(self.profile_source.currentData() or "")
        if connection_id.startswith("builtin:"):
            template = get_connection_template(connection_id.split(":", 1)[1])
            return template.create_profile(profile_id=connection_id) if template is not None else None
        return self._profiles.get(connection_id)

    def _load_selected_connection(self) -> None:
        profile = self._selected_connection()
        if profile is None:
            return
        values = {
            "profile_name": profile.name,
            "profile_api_key": profile.api_key,
            "profile_chat_endpoint": profile.chat_endpoint,
            "profile_chat_model": profile.chat_model,
            "profile_claude_base_url": profile.claude_base_url,
            "profile_claude_model": profile.claude_model,
            "profile_claude_heavy_model": profile.claude_heavy_model,
            "profile_claude_balanced_model": profile.claude_balanced_model,
            "profile_claude_light_model": profile.claude_light_model,
            "profile_claude_subagent_model": profile.claude_subagent_model,
            "profile_claude_effort_level": profile.claude_effort_level,
            "profile_codex_base_url": profile.codex_base_url,
            "profile_codex_model": profile.codex_model,
        }
        for name, value in values.items():
            getattr(self, name).setText(value)

    def _profile_from_fields(self, profile_id: str) -> AiConnectionProfile:
        selected = self._selected_connection()
        return AiConnectionProfile(
            profile_id=profile_id,
            name=self.profile_name.text().strip() or self._i18n.t("connections.unnamed_connection"),
            template_id=selected.template_id if selected is not None else "custom",
            api_key=self.profile_api_key.text().strip(),
            chat_endpoint=self.profile_chat_endpoint.text().strip(),
            chat_model=self.profile_chat_model.text().strip(),
            claude_base_url=self.profile_claude_base_url.text().strip(),
            claude_model=self.profile_claude_model.text().strip(),
            claude_heavy_model=self.profile_claude_heavy_model.text().strip(),
            claude_balanced_model=self.profile_claude_balanced_model.text().strip(),
            claude_light_model=self.profile_claude_light_model.text().strip(),
            claude_subagent_model=self.profile_claude_subagent_model.text().strip(),
            claude_effort_level=self.profile_claude_effort_level.text().strip(),
            codex_base_url=self.profile_codex_base_url.text().strip(),
            codex_model=self.profile_codex_model.text().strip(),
        )

    def _new_connection(self) -> None:
        index = self.profile_source.findData("builtin:custom")
        self.profile_source.setCurrentIndex(max(0, index))

    def _save_connection(self) -> None:
        selected_id = str(self.profile_source.currentData() or "")
        profile_id = selected_id if selected_id in self._profiles else f"profile_{uuid4().hex[:10]}"
        self._profiles[profile_id] = self._profile_from_fields(profile_id)
        self._refresh_profile_source(profile_id)
        self._refresh_assignments()

    def _duplicate_connection(self) -> None:
        profile_id = f"profile_{uuid4().hex[:10]}"
        profile = self._profile_from_fields(profile_id)
        self._profiles[profile_id] = AiConnectionProfile(
            **{**profile.__dict__, "name": f"{profile.name} {self._i18n.t('connections.copy_suffix')}"}
        )
        self._refresh_profile_source(profile_id)
        self._refresh_assignments()

    def _delete_connection(self) -> None:
        profile_id = str(self.profile_source.currentData() or "")
        if profile_id not in self._profiles:
            QMessageBox.information(self, self._i18n.t("connections.title"), self._i18n.t("connections.builtin_readonly"))
            return
        answer = QMessageBox.question(
            self,
            self._i18n.t("connections.title"),
            self._i18n.t("connections.delete_connection_confirm", name=self._profiles[profile_id].name),
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        self._profiles.pop(profile_id)
        if self.chat_connection.currentData() == profile_id:
            self.chat_connection.setCurrentIndex(0)
        if self.agent_connection.currentData() == profile_id:
            self.agent_connection.setCurrentIndex(0)
        self._refresh_profile_source("builtin:pollinations")
        self._refresh_assignments()

    def _test_chat_connection(self) -> None:
        if self._connection_test_task is not None:
            return
        token = uuid4().hex
        task = _ConnectionTestTask(
            token=token,
            endpoint=self.profile_chat_endpoint.text().strip(),
            api_key=self.profile_api_key.text().strip(),
            model=self.profile_chat_model.text().strip(),
        )
        self._connection_test_token = token
        self._connection_test_task = task
        self.test_chat_button.setEnabled(False)
        self.test_chat_button.setText(self._i18n.t("connections.testing"))
        self.connection_test_status.setText(self._i18n.t("connections.testing.detail"))
        self.connection_test_status.show()
        task.signals.completed.connect(self._handle_connection_test_result)
        QThreadPool.globalInstance().start(task)

    @Slot(str, object)
    def _handle_connection_test_result(self, token: str, result: object) -> None:
        if token != self._connection_test_token or not isinstance(result, ConnectionTestResult):
            return
        self._connection_test_task = None
        self._connection_test_token = ""
        self.test_chat_button.setEnabled(True)
        self.test_chat_button.setText(self._i18n.t("connections.test_chat"))
        key = "connections.connection_ok" if result.ok else "connections.connection_failed"
        message = self._i18n.t(key, endpoint=result.endpoint, reason=result.reason or str(result.status_code))
        self.connection_test_status.setText(message)
        QMessageBox.information(
            self,
            self._i18n.t("connections.title"),
            message,
        )

    def reject(self) -> None:
        self._connection_test_token = ""
        self._connection_test_task = None
        super().reject()

    def _save(self) -> None:
        selected_id = str(self.profile_source.currentData() or "")
        if selected_id in self._profiles:
            self._profiles[selected_id] = self._profile_from_fields(selected_id)
        self.settings_saved.emit(
            {
                "ai": {
                    "chat_connection_id": str(self.chat_connection.currentData() or "builtin:pollinations"),
                    "agent_connection_id": str(self.agent_connection.currentData() or ""),
                    "profiles": tuple(self._profiles.values()),
                },
            }
        )


def _section(text: str) -> QLabel:
    label = QLabel(text)
    label.setObjectName("sectionTitle")
    return label


def _dialog_font() -> QFont:
    font = QFont("Microsoft YaHei UI")
    font.setPointSizeF(10.0)
    font.setHintingPreference(QFont.HintingPreference.PreferFullHinting)
    font.setStyleStrategy(
        QFont.StyleStrategy.PreferQuality | QFont.StyleStrategy.PreferAntialias
    )
    return font


def _wrap_label(text: str) -> QLabel:
    label = QLabel(text)
    label.setWordWrap(True)
    return label


def _card() -> QFrame:
    frame = QFrame()
    frame.setObjectName("card")
    return frame
