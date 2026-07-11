from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QEasingCurve, QPoint, QPropertyAnimation, Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QFont, QShowEvent
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSlider,
    QSpinBox,
    QStackedWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from lumina_lite.avatar.registry import list_avatar_characters
from lumina_lite.companion.agent_runtime import default_agent_cli_argv
from lumina_lite.config.ai_connections import resolve_connection
from lumina_lite.config.models import AppConfig
from lumina_lite.desktop.i18n import (
    SUPPORTED_LANGUAGES,
    Translator,
    normalize_language,
    translator,
)
from lumina_lite.providers.stt.audio_capture import list_input_devices


class SettingsDialog(QDialog):
    settings_saved = Signal(dict)

    def __init__(self, *, config: AppConfig, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._config = config
        self._i18n = translator(config.app.language)
        self.setWindowTitle(f"{config.app.name} · {self._i18n.t('settings.title')}")
        self.setFont(_settings_font())
        self._opening_animation_started = False
        self._opening_animations: list[QPropertyAnimation] = []
        self._config_recovery_card_widget: QFrame | None = None
        self._build_ui()
        self._apply_readable_font()
        self._fit_to_parent()

    def _apply_readable_font(self) -> None:
        for widget in self.findChildren(QWidget):
            font = _settings_font()
            object_name = widget.objectName()
            if object_name in {"sideTab", "saveButton", "plainButton"}:
                font.setWeight(QFont.Weight.Bold)
            elif object_name == "settingsHeader":
                font.setPointSizeF(18.0)
                font.setWeight(QFont.Weight.Bold)
            elif object_name == "sectionTitle":
                font.setWeight(QFont.Weight.Bold)
            elif object_name == "sliderValue":
                font.setFamily("Consolas")
                font.setPointSizeF(9.0)
            elif object_name == "sliderHint":
                font.setPointSizeF(9.0)
            widget.setFont(font)

    def set_initial_tab(self, tab_id: str) -> None:
        index = {
            "general": 0,
            "character": 1,
            "voice": 2,
            "agent": 3,
        }.get(tab_id, 0)
        self.tabs.setCurrentIndex(index)

    def _build_ui(self) -> None:
        self.setStyleSheet(
            """
            QDialog {
                background: qlineargradient(x1:0, y1:0, x2:1, y2:1,
                    stop:0 #eef2ff, stop:0.5 #fae8ff, stop:1 #f0fdf4);
                color: #1f2937;
            }
            QLabel {
                color: #1f2937;
            }
            QFrame#settingsBody {
                border: 1px solid rgba(255, 255, 255, 150);
                border-radius: 22px;
                background: rgba(255, 255, 255, 175);
            }
            QFrame#settingsSidebar {
                border-right: 1px solid rgba(255, 255, 255, 150);
                background: rgba(255, 255, 255, 75);
                border-top-left-radius: 22px;
                border-bottom-left-radius: 22px;
            }
            QFrame#settingsCard {
                background: rgba(255, 255, 255, 150);
                border: 1px solid rgba(255, 255, 255, 155);
                border-radius: 12px;
            }
            QPushButton#sideTab {
                min-height: 42px;
                padding: 0 16px;
                border-radius: 15px;
                border: none;
                text-align: left;
                color: #475569;
                background: transparent;
            }
            QPushButton#sideTab[active="true"] {
                color: white;
                background: qlineargradient(x1:0, y1:0, x2:1, y2:1,
                    stop:0 #f472b6, stop:1 #db2777);
            }
            QLineEdit, QComboBox, QSpinBox {
                min-height: 34px;
                border-radius: 12px;
                border: 1px solid rgba(236, 72, 153, 55);
                background: rgba(255, 255, 255, 150);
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
            QLabel#sectionTitle {
                color: #ec4899;
            }
            QPushButton#saveButton {
                min-height: 38px;
                padding: 0 24px;
                border-radius: 13px;
                border: none;
                color: white;
                background: qlineargradient(x1:0, y1:0, x2:1, y2:1,
                    stop:0 #ec4899, stop:1 #8b5cf6);
            }
            QPushButton#plainButton {
                min-height: 38px;
                padding: 0 20px;
                border-radius: 13px;
                border: 1px solid rgba(0, 0, 0, 18);
                background: rgba(255, 255, 255, 180);
                color: #475569;
            }
            QSlider::groove:horizontal {
                height: 6px;
                border-radius: 3px;
                background: rgba(209, 213, 219, 190);
            }
            QSlider::handle:horizontal {
                width: 18px;
                margin: -6px 0;
                border-radius: 9px;
                background: white;
                border: 3px solid #ec4899;
            }
            """
        )
        root = QVBoxLayout(self)
        root.setContentsMargins(22, 18, 22, 16)
        root.setSpacing(12)

        tr = self._i18n.t
        header = QLabel(tr("settings.title"))
        header.setObjectName("settingsHeader")
        header.setStyleSheet("color: #1f2937; padding-left: 4px;")
        root.addWidget(header)

        body = QFrame()
        body.setObjectName("settingsBody")
        body_layout = QHBoxLayout(body)
        body_layout.setContentsMargins(0, 0, 0, 0)
        body_layout.setSpacing(0)

        sidebar = QFrame()
        sidebar.setObjectName("settingsSidebar")
        sidebar.setFixedWidth(190)
        sidebar_layout = QVBoxLayout(sidebar)
        sidebar_layout.setContentsMargins(18, 24, 18, 18)
        sidebar_layout.setSpacing(8)
        self._tab_buttons: list[QPushButton] = []
        for index, label in enumerate(
            (
                tr("settings.tab.general"),
                tr("settings.tab.character"),
                tr("settings.tab.voice"),
                tr("settings.tab.agent"),
            )
        ):
            button = QPushButton(label)
            button.setObjectName("sideTab")
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.clicked.connect(lambda checked=False, index=index: self._select_tab(index))
            sidebar_layout.addWidget(button)
            self._tab_buttons.append(button)
        sidebar_layout.addStretch(1)

        self.tabs = QStackedWidget()
        self.tabs.addWidget(_scrollable(self._general_tab()))
        self.tabs.addWidget(_scrollable(self._character_tab()))
        self.tabs.addWidget(_scrollable(self._voice_tab()))
        self.tabs.addWidget(_scrollable(self._agent_tab()))
        body_layout.addWidget(sidebar)
        body_layout.addWidget(self.tabs, 1)
        root.addWidget(body, 1)
        self._select_tab(0)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        close_button = QPushButton(tr("common.close"))
        close_button.setObjectName("plainButton")
        close_button.clicked.connect(self.accept)
        save_button = QPushButton(tr("common.save"))
        save_button.setObjectName("saveButton")
        save_button.clicked.connect(self._save)
        buttons.addWidget(close_button)
        buttons.addWidget(save_button)
        root.addLayout(buttons)

    def _select_tab(self, index: int) -> None:
        self.tabs.setCurrentIndex(index)
        for button_index, button in enumerate(self._tab_buttons):
            button.setProperty("active", button_index == index)
            button.style().unpolish(button)
            button.style().polish(button)
            button.update()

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
        target_pos = self.pos()
        self.setWindowOpacity(0.0)
        self.move(target_pos + QPoint(0, 20))

        opacity_animation = QPropertyAnimation(self, b"windowOpacity", self)
        opacity_animation.setDuration(300)
        opacity_animation.setStartValue(0.0)
        opacity_animation.setEndValue(1.0)
        opacity_animation.setEasingCurve(QEasingCurve.Type.OutCubic)

        position_animation = QPropertyAnimation(self, b"pos", self)
        position_animation.setDuration(300)
        position_animation.setStartValue(target_pos + QPoint(0, 20))
        position_animation.setEndValue(target_pos)
        position_animation.setEasingCurve(QEasingCurve.Type.OutCubic)

        self._opening_animations = [opacity_animation, position_animation]
        opacity_animation.start()
        position_animation.start()

    def _general_tab(self) -> QWidget:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(34, 30, 34, 30)
        layout.setSpacing(18)

        recovery_card = self._config_recovery_card()
        if recovery_card is not None:
            self._config_recovery_card_widget = recovery_card
            layout.addWidget(recovery_card)

        profile_card = _settings_card()
        profile_layout = QFormLayout(profile_card)
        _prepare_form(profile_layout)
        self.user_name = QLineEdit(self._config.companion.user_name)
        self.language = QComboBox()
        for language in SUPPORTED_LANGUAGES:
            label_key = "common.chinese" if language == "zh-CN" else "common.english"
            self.language.addItem(self._i18n.t(label_key), language)
        current_language = self.language.findData(normalize_language(self._config.app.language))
        self.language.setCurrentIndex(max(0, current_language))
        profile_layout.addRow(_section(self._i18n.t("common.profile")), QLabel(""))
        _add_form_row(profile_layout, self._i18n.t("settings.your_name"), self.user_name)
        _add_form_row(profile_layout, self._i18n.t("common.language"), self.language)
        layout.addWidget(profile_card)

        appearance_card = _settings_card()
        appearance_layout = QFormLayout(appearance_card)
        _prepare_form(appearance_layout)
        self.memory_path = QLineEdit(str(self._config.memory.path))
        self.memory_turn_limit = QSpinBox()
        self.memory_turn_limit.setRange(1, 100)
        self.memory_turn_limit.setValue(self._config.memory.recent_turn_limit)
        self.memory_overflow = QComboBox()
        self.memory_overflow.addItem(self._i18n.t("memory.overflow.slide"), "slide")
        self.memory_overflow.addItem(self._i18n.t("memory.overflow.reset"), "reset")
        self.memory_overflow.setCurrentIndex(
            max(0, self.memory_overflow.findData(self._config.memory.overflow_strategy))
        )
        self.background_image = QLineEdit(self._config.desktop.background_image)
        background_label_text = self._i18n.t("settings.background_image")
        self.background_image.setAccessibleName(background_label_text)
        browse_background = QPushButton(self._i18n.t("common.browse"))
        browse_background.setObjectName("plainButton")
        browse_background.setAccessibleName(
            f"{background_label_text} · {self._i18n.t('common.browse')}"
        )
        browse_background.clicked.connect(self._browse_background_image)
        background_row = QHBoxLayout()
        background_row.setContentsMargins(0, 0, 0, 0)
        background_row.setSpacing(10)
        background_row.addWidget(self.background_image, 1)
        background_row.addWidget(browse_background)
        background_widget = QWidget()
        background_widget.setLayout(background_row)
        appearance_layout.addRow(_section(self._i18n.t("settings.appearance")), QLabel(""))
        background_label = _add_form_row(appearance_layout, background_label_text, background_widget)
        background_label.setBuddy(self.background_image)
        _add_form_row(
            appearance_layout,
            self._i18n.t("settings.avatar_rendering"),
            _wrap_label(self._i18n.t("settings.avatar_rendering.detail")),
        )
        layout.addWidget(appearance_card)

        memory_card = _settings_card()
        memory_layout = QFormLayout(memory_card)
        _prepare_form(memory_layout)
        memory_layout.addRow(_section(self._i18n.t("main.memory")), QLabel(""))
        _add_form_row(memory_layout, self._i18n.t("settings.memory_path"), self.memory_path)
        _add_form_row(memory_layout, self._i18n.t("memory.context_window"), self.memory_turn_limit)
        _add_form_row(memory_layout, self._i18n.t("memory.overflow_strategy"), self.memory_overflow)
        _add_form_row(
            memory_layout,
            self._i18n.t("settings.memory_boundary"),
            _wrap_label(self._i18n.t("settings.memory_boundary.detail")),
        )
        layout.addWidget(memory_card)
        layout.addStretch(1)
        return tab

    def _config_recovery_card(self) -> QFrame | None:
        if not self._config.config_recovery.recovered:
            return None
        card = _settings_card()
        layout = QFormLayout(card)
        _prepare_form(layout)
        open_button = QPushButton(self._i18n.t("settings.open_config_location"))
        open_button.setObjectName("plainButton")
        open_button.clicked.connect(self._open_config_recovery_location)
        content = QWidget()
        content_layout = QVBoxLayout(content)
        content_layout.setContentsMargins(0, 0, 0, 0)
        content_layout.setSpacing(10)
        content_layout.addWidget(_wrap_label(_settings_config_recovery_text(self._config, self._i18n)))
        content_layout.addWidget(open_button, 0, Qt.AlignmentFlag.AlignLeft)
        layout.addRow(_section(self._i18n.t("settings.config_recovery")), QLabel(""))
        _add_form_row(layout, self._i18n.t("common.status"), content)
        return card

    def _open_config_recovery_location(self) -> None:
        location = _config_recovery_location(self._config)
        if location:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(location)))

    def _character_tab(self) -> QWidget:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(34, 30, 34, 30)
        layout.setSpacing(18)

        character_card = _settings_card()
        character_layout = QFormLayout(character_card)
        _prepare_form(character_layout)
        self.character_id = QComboBox()
        characters = list_avatar_characters()
        if characters:
            for character in characters:
                self.character_id.addItem(
                    f"{character.display_name} ({character.character_id})",
                    character.character_id,
                )
            current_index = self.character_id.findData(self._config.companion.character_id)
            if current_index >= 0:
                self.character_id.setCurrentIndex(current_index)
        else:
            self.character_id.addItem(self._config.companion.character_id, self._config.companion.character_id)
        character_layout.addRow(_section(self._i18n.t("settings.tab.character")), QLabel(""))
        _add_form_row(character_layout, self._i18n.t("settings.current_character"), self.character_id)
        manifest_label = _wrap_label(
            str(characters[self.character_id.currentIndex()].manifest_path)
            if characters and self.character_id.currentIndex() >= 0
            else self._i18n.t("settings.no_manifest")
        )
        _add_form_row(character_layout, self._i18n.t("settings.avatar_manifest"), manifest_label)
        layout.addWidget(character_card)

        persona_card = _settings_card()
        persona_layout = QFormLayout(persona_card)
        _prepare_form(persona_layout)
        self.system_prompt = QTextEdit()
        self.system_prompt.setPlainText(self._config.companion.system_prompt)
        self.system_prompt.setMinimumHeight(130)
        self.system_prompt.setStyleSheet(
            """
            QTextEdit {
                border-radius: 12px;
                border: 1px solid rgba(236, 72, 153, 55);
                background: rgba(255, 255, 255, 150);
                padding: 8px 10px;
                color: #374151;
            }
            """
        )
        persona_layout.addRow(_section(self._i18n.t("settings.persona")), QLabel(""))
        _add_form_row(persona_layout, self._i18n.t("settings.system_prompt"), self.system_prompt)
        layout.addWidget(persona_card)

        interaction_card = _settings_card()
        interaction_layout = QFormLayout(interaction_card)
        _prepare_form(interaction_layout)
        interaction_layout.addRow(_section(self._i18n.t("settings.interaction")), QLabel(""))
        _add_form_row(
            interaction_layout,
            self._i18n.t("settings.avatar_runtime"),
            _wrap_label(self._i18n.t("settings.avatar_runtime.detail")),
        )
        _add_form_row(
            interaction_layout,
            self._i18n.t("settings.switching"),
            _wrap_label(self._i18n.t("settings.switching.detail")),
        )
        layout.addWidget(interaction_card)
        layout.addStretch(1)
        return tab

    def _browse_background_image(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            self._i18n.t("settings.choose_background"),
            "",
            "Images (*.png *.jpg *.jpeg *.webp *.bmp)",
        )
        if path:
            self.background_image.setText(path)

    def _voice_tab(self) -> QWidget:
        tab = QWidget()
        layout = QFormLayout(tab)
        layout.setContentsMargins(34, 30, 34, 30)
        _prepare_form(layout, vertical_spacing=16)
        self.tts = QComboBox()
        self.tts.addItems(["none", "edge", "sapi"])
        self.tts.setCurrentText(self._config.providers.tts)
        self.tts_voice = QLineEdit(self._config.providers.tts_voice)
        self.tts_rate = QLineEdit(self._config.providers.tts_rate)
        self.tts_pitch = QLineEdit(self._config.providers.tts_pitch)
        self.stt = QComboBox()
        self.stt.addItems(["none", "sensevoice"])
        self.stt.setCurrentText(self._config.providers.stt)
        self.audio_device_name = QComboBox()
        self.audio_device_name.addItem(self._i18n.t("settings.default_mic"), "")
        devices = list_input_devices()
        for device in devices:
            self.audio_device_name.addItem(
                f"{device.name} ({device.hostapi}, {device.channels}ch)",
                device.name,
            )
        if not devices:
            self.audio_device_name.addItem(self._i18n.t("settings.no_input_device"), "")
        current_device_index = self.audio_device_name.findData(self._config.audio.device_name)
        if current_device_index < 0 and self._config.audio.device_name:
            self.audio_device_name.addItem(
                self._i18n.t("settings.device_missing", device=self._config.audio.device_name),
                self._config.audio.device_name,
            )
            current_device_index = self.audio_device_name.count() - 1
        if current_device_index >= 0:
            self.audio_device_name.setCurrentIndex(current_device_index)
        self.vad_aggressiveness = QComboBox()
        self.vad_aggressiveness.addItem(self._i18n.t("settings.vad.0"), 0)
        self.vad_aggressiveness.addItem(self._i18n.t("settings.vad.1"), 1)
        self.vad_aggressiveness.addItem(self._i18n.t("settings.vad.2"), 2)
        self.vad_aggressiveness.addItem(self._i18n.t("settings.vad.3"), 3)
        current_vad = self.vad_aggressiveness.findData(self._config.audio.vad_aggressiveness)
        self.vad_aggressiveness.setCurrentIndex(max(0, current_vad))
        self.speech_start_threshold, self.speech_start_value = _slider_widget(
            low=30,
            high=95,
            value=round(self._config.audio.speech_start_threshold * 100),
            scale=100,
            low_label=self._i18n.t("settings.easy_trigger"),
            high_label=self._i18n.t("settings.strict_filter"),
        )
        self.speech_end_threshold, self.speech_end_value = _slider_widget(
            low=7,
            high=30,
            value=round(self._config.audio.speech_end_threshold * 100),
            scale=100,
            low_label=self._i18n.t("settings.pause_tolerant"),
            high_label=self._i18n.t("settings.quick_cutoff"),
        )
        self.min_speech_frames = QSpinBox()
        self.min_speech_frames.setRange(5, 100)
        self.min_speech_frames.setValue(self._config.audio.min_speech_frames)
        layout.addRow(_section(self._i18n.t("settings.voice")), QLabel(""))
        _add_form_row(layout, self._i18n.t("settings.tts_provider"), self.tts)
        _add_form_row(layout, self._i18n.t("settings.tts_voice"), self.tts_voice)
        _add_form_row(layout, self._i18n.t("settings.tts_rate"), self.tts_rate)
        _add_form_row(layout, self._i18n.t("settings.tts_pitch"), self.tts_pitch)
        _add_form_row(layout, self._i18n.t("settings.stt_provider"), self.stt)
        _add_form_row(layout, self._i18n.t("settings.input_device"), self.audio_device_name)
        _add_form_row(layout, self._i18n.t("settings.noise_filter"), self.vad_aggressiveness)
        speech_start_text = self._i18n.t("settings.speech_start")
        speech_start_label = _add_form_row(layout, speech_start_text, self.speech_start_threshold)
        self.speech_start_threshold.slider.setAccessibleName(speech_start_text)
        speech_start_label.setBuddy(self.speech_start_threshold.slider)
        speech_end_text = self._i18n.t("settings.speech_end")
        speech_end_label = _add_form_row(layout, speech_end_text, self.speech_end_threshold)
        self.speech_end_threshold.slider.setAccessibleName(speech_end_text)
        speech_end_label.setBuddy(self.speech_end_threshold.slider)
        _add_form_row(layout, self._i18n.t("settings.min_frames"), self.min_speech_frames)
        _add_form_row(layout, self._i18n.t("settings.voice_status"), QLabel(self._i18n.t("settings.voice_status.detail")))
        return tab

    def _agent_tab(self) -> QWidget:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(34, 30, 34, 30)
        layout.setSpacing(18)

        mode_card = _settings_card()
        mode_layout = QFormLayout(mode_card)
        _prepare_form(mode_layout)
        self.agent_mode = QComboBox()
        self.agent_mode.addItem(self._i18n.t("settings.chat_mode"), "chat")
        self.agent_mode.addItem(self._i18n.t("settings.agent_mode"), "agent")
        current_mode = self.agent_mode.findData(self._config.agent.mode)
        self.agent_mode.setCurrentIndex(max(0, current_mode))
        mode_layout.addRow(_section(self._i18n.t("settings.mode")), QLabel(""))
        _add_form_row(mode_layout, self._i18n.t("settings.default_mode"), self.agent_mode)
        self.agent_engine = QComboBox()
        self.agent_engine.addItem(self._i18n.t("settings.agent_engine.local_tools"), "local_tools")
        self.agent_engine.addItem(self._i18n.t("settings.agent_engine.claude_code"), "claude_code")
        self.agent_engine.addItem(self._i18n.t("settings.agent_engine.codex_cli"), "codex_cli")
        current_engine = self.agent_engine.findData(self._config.agent.engine)
        self.agent_engine.setCurrentIndex(max(0, current_engine))
        _add_form_row(mode_layout, self._i18n.t("settings.agent_engine"), self.agent_engine)
        agent_connection = resolve_connection(
            self._config.ai,
            self._config.ai.agent_connection_id,
        )
        agent_connection_name = (
            agent_connection.name
            if agent_connection is not None
            else self._i18n.t("settings.agent_connection.none")
        )
        self.agent_connection_value = _wrap_label(agent_connection_name)
        self.agent_connection_label = _add_form_row(
            mode_layout,
            self._i18n.t("settings.agent_connection"),
            self.agent_connection_value,
        )
        self.agent_cli_executable = QLineEdit(self._config.agent.cli_executable)
        self.agent_cli_executable.setPlaceholderText(
            _agent_cli_default_executable(str(self.agent_engine.currentData() or ""))
        )
        self.agent_cli_executable_label = _add_form_row(
            mode_layout,
            self._i18n.t("settings.agent_cli_executable"),
            self.agent_cli_executable,
        )
        self.agent_cli_hint = _wrap_label(
            _agent_cli_executable_hint(
                str(self.agent_engine.currentData() or ""),
                self._i18n,
            )
        )
        self.agent_cli_hint_label = _add_form_row(
            mode_layout,
            self._i18n.t("settings.agent_cli_default"),
            self.agent_cli_hint,
        )
        self.agent_engine.currentIndexChanged.connect(self._sync_agent_cli_hint)
        self.agent_permission_mode = QComboBox()
        self.agent_permission_mode.addItem(self._i18n.t("settings.agent_permission.plan"), "plan")
        self.agent_permission_mode.addItem(self._i18n.t("settings.agent_permission.edit"), "accept_edits")
        current_permission = self.agent_permission_mode.findData(self._config.agent.permission_mode)
        self.agent_permission_mode.setCurrentIndex(max(0, current_permission))
        self.agent_permission_label = _add_form_row(
            mode_layout,
            self._i18n.t("settings.agent_permission_mode"),
            self.agent_permission_mode,
        )
        _add_form_row(
            mode_layout,
            self._i18n.t("settings.behavior"),
            _wrap_label(self._i18n.t("settings.behavior.detail")),
        )
        _add_form_row(
            mode_layout,
            self._i18n.t("settings.agent_boundary"),
            _wrap_label(self._i18n.t("settings.agent_boundary.detail")),
        )
        layout.addWidget(mode_card)

        workspace_card = _settings_card()
        workspace_layout = QFormLayout(workspace_card)
        _prepare_form(workspace_layout)
        self.agent_workspace_root = QLineEdit(str(self._config.agent.workspace_root))
        workspace_label_text = self._i18n.t("settings.authorized_folder")
        self.agent_workspace_root.setAccessibleName(workspace_label_text)
        browse_workspace = QPushButton(self._i18n.t("common.browse"))
        browse_workspace.setObjectName("plainButton")
        browse_workspace.setAccessibleName(
            f"{workspace_label_text} · {self._i18n.t('common.browse')}"
        )
        browse_workspace.clicked.connect(self._browse_agent_workspace)
        workspace_row = QHBoxLayout()
        workspace_row.setContentsMargins(0, 0, 0, 0)
        workspace_row.setSpacing(10)
        workspace_row.addWidget(self.agent_workspace_root, 1)
        workspace_row.addWidget(browse_workspace)
        workspace_widget = QWidget()
        workspace_widget.setLayout(workspace_row)
        workspace_layout.addRow(_section(self._i18n.t("settings.workspace")), QLabel(""))
        workspace_label = _add_form_row(workspace_layout, workspace_label_text, workspace_widget)
        workspace_label.setBuddy(self.agent_workspace_root)
        _add_form_row(
            workspace_layout,
            self._i18n.t("settings.boundary"),
            _wrap_label(self._i18n.t("settings.boundary.detail")),
        )
        layout.addWidget(workspace_card)
        layout.addStretch(1)
        self._sync_agent_cli_hint()
        return tab

    def _sync_agent_cli_hint(self) -> None:
        engine = str(self.agent_engine.currentData() or "")
        self.agent_cli_executable.setPlaceholderText(_agent_cli_default_executable(engine))
        self.agent_cli_hint.setText(_agent_cli_executable_hint(engine, self._i18n))
        uses_external_cli = engine in {"claude_code", "codex_cli"}
        if engine == "claude_code":
            self.agent_permission_mode.setCurrentIndex(self.agent_permission_mode.findData("plan"))
        self.agent_permission_mode.setEnabled(engine == "codex_cli")
        for label, field in (
            (self.agent_connection_label, self.agent_connection_value),
            (self.agent_cli_executable_label, self.agent_cli_executable),
            (self.agent_cli_hint_label, self.agent_cli_hint),
            (self.agent_permission_label, self.agent_permission_mode),
        ):
            label.setVisible(uses_external_cli)
            field.setVisible(uses_external_cli)

    def _browse_agent_workspace(self) -> None:
        path = QFileDialog.getExistingDirectory(
            self,
            self._i18n.t("settings.choose_workspace"),
            self.agent_workspace_root.text().strip() or str(self._config.agent.workspace_root),
        )
        if path:
            self.agent_workspace_root.setText(path)

    def _save(self) -> None:
        engine = str(self.agent_engine.currentData() or "local_tools")
        cli_executable = (
            "" if engine == "local_tools" else self.agent_cli_executable.text().strip()
        )
        self.settings_saved.emit(
            {
                "app": {
                    "language": str(self.language.currentData() or self._config.app.language),
                },
                "desktop": {
                    "background_image": self.background_image.text().strip(),
                },
                "companion": {
                    "character_id": str(
                        self.character_id.currentData() or self._config.companion.character_id
                    ),
                    "user_name": self.user_name.text().strip() or self._config.companion.user_name,
                    "system_prompt": self.system_prompt.toPlainText().strip()
                    or self._config.companion.system_prompt,
                },
                "memory": {
                    "path": self.memory_path.text().strip() or str(self._config.memory.path),
                    "recent_turn_limit": self.memory_turn_limit.value(),
                    "overflow_strategy": str(self.memory_overflow.currentData() or "slide"),
                },
                "providers": {
                    "tts": self.tts.currentText(),
                    "tts_voice": self.tts_voice.text().strip() or self._config.providers.tts_voice,
                    "tts_rate": self.tts_rate.text().strip() or self._config.providers.tts_rate,
                    "tts_pitch": self.tts_pitch.text().strip() or self._config.providers.tts_pitch,
                    "stt": self.stt.currentText(),
                },
                "audio": {
                    "device_name": str(self.audio_device_name.currentData() or ""),
                    "vad_aggressiveness": int(self.vad_aggressiveness.currentData() or 0),
                    "speech_start_threshold": self.speech_start_threshold.value() / 100,
                    "speech_end_threshold": self.speech_end_threshold.value() / 100,
                    "min_speech_frames": self.min_speech_frames.value(),
                },
                "agent": {
                    "mode": str(self.agent_mode.currentData() or "chat"),
                    "engine": engine,
                    "workspace_root": self.agent_workspace_root.text().strip()
                    or str(self._config.agent.workspace_root),
                    "permission_mode": str(self.agent_permission_mode.currentData() or "plan"),
                    "cli_executable": cli_executable,
                },
            }
        )
        if self._config_recovery_card_widget is not None:
            self._config_recovery_card_widget.hide()


def _section(text: str) -> QLabel:
    label = QLabel(text)
    label.setObjectName("sectionTitle")
    return label


def _settings_font() -> QFont:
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


def _agent_cli_default_executable(engine: str) -> str:
    command = default_agent_cli_argv(engine)
    return command[0] if command else ""


def _agent_cli_executable_hint(engine: str, tr: Translator) -> str:
    executable = _agent_cli_default_executable(engine)
    if executable:
        return tr.t("settings.agent_cli_default.detail", executable=executable)
    return tr.t("settings.agent_cli_default.local_tools")


def _settings_config_recovery_text(config: AppConfig, tr: Translator) -> str:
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


def _config_recovery_location(config: AppConfig) -> Path | None:
    source_path = config.config_recovery.source_path.strip()
    if not source_path:
        return None
    path = Path(source_path).expanduser()
    if not path.is_absolute():
        path = path.resolve()
    if path.suffix:
        return path.parent
    return path


def _prepare_form(layout: QFormLayout, *, vertical_spacing: int = 12) -> None:
    layout.setVerticalSpacing(vertical_spacing)
    layout.setHorizontalSpacing(18)
    layout.setLabelAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
    layout.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)


def _add_form_row(layout: QFormLayout, label_text: str, field: QWidget) -> QLabel:
    label = QLabel(label_text)
    label.setFixedWidth(120)
    label.setWordWrap(True)
    label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
    label.setBuddy(field)
    if not field.accessibleName():
        field.setAccessibleName(label_text)
    layout.addRow(label, field)
    return label


def _scrollable(widget: QWidget) -> QScrollArea:
    area = QScrollArea()
    area.setWidget(widget)
    area.setWidgetResizable(True)
    area.setFrameShape(QFrame.Shape.NoFrame)
    area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    area.setStyleSheet(
        """
        QScrollArea { background: transparent; border: none; }
        QScrollArea > QWidget > QWidget { background: transparent; }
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
        """
    )
    return area


def _settings_card() -> QFrame:
    frame = QFrame()
    frame.setObjectName("settingsCard")
    return frame


class SliderControl(QFrame):
    def __init__(
        self,
        *,
        low: int,
        high: int,
        value: int,
        scale: int,
        low_label: str,
        high_label: str,
    ) -> None:
        super().__init__()
        self._scale = scale
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        top = QHBoxLayout()
        top.addStretch(1)
        self.value_label = QLabel(_scaled_value_text(value, scale))
        self.value_label.setObjectName("sliderValue")
        self.value_label.setStyleSheet("color:#475569;")
        top.addWidget(self.value_label)
        layout.addLayout(top)
        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.slider.setRange(low, high)
        self.slider.setValue(value)
        self.slider.valueChanged.connect(
            lambda raw: self.value_label.setText(_scaled_value_text(raw, self._scale))
        )
        layout.addWidget(self.slider)
        hints = QHBoxLayout()
        left = QLabel(low_label)
        right = QLabel(high_label)
        for label in (left, right):
            label.setObjectName("sliderHint")
            label.setStyleSheet("color:#64748b;")
        hints.addWidget(left)
        hints.addStretch(1)
        hints.addWidget(right)
        layout.addLayout(hints)

    def value(self) -> int:
        return self.slider.value()


def _slider_widget(
    *,
    low: int,
    high: int,
    value: int,
    scale: int,
    low_label: str,
    high_label: str,
) -> tuple[SliderControl, QLabel]:
    control = SliderControl(
        low=low,
        high=high,
        value=value,
        scale=scale,
        low_label=low_label,
        high_label=high_label,
    )
    return control, control.value_label


def _scaled_value_text(value: int, scale: int) -> str:
    return f"{value / scale:.2f}".rstrip("0").rstrip(".")
