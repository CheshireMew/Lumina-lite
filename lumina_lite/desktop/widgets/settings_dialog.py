from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QEasingCurve, QPoint, QPropertyAnimation, Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFormLayout,
    QFrame,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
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
from lumina_lite.companion.agent_runtime import default_agent_cli_command
from lumina_lite.config.connection_test import test_chat_completion_connection
from lumina_lite.config.llm_presets import get_provider_preset, provider_preset_ids
from lumina_lite.config.models import AppConfig
from lumina_lite.config.writer import save_config
from lumina_lite.desktop.i18n import SUPPORTED_LANGUAGES, normalize_language, translator
from lumina_lite.providers.stt.audio_capture import list_input_devices


class SettingsDialog(QDialog):
    settings_saved = Signal(dict)

    def __init__(self, *, config: AppConfig, parent=None) -> None:
        super().__init__(parent)
        self._config = config
        self._i18n = translator(config.app.language)
        self.setWindowTitle(self._i18n.t("settings.title"))
        self._opening_animation_started = False
        self._opening_animations: list[QPropertyAnimation] = []
        self._config_recovery_card_widget: QFrame | None = None
        self._build_ui()
        self._fit_to_parent()

    def set_initial_tab(self, tab_id: str) -> None:
        index = {
            "general": 0,
            "character": 1,
            "voice": 2,
            "voiceprint": 3,
            "agent": 4,
        }.get(tab_id, 0)
        self.tabs.setCurrentIndex(index)

    def _build_ui(self) -> None:
        self.setStyleSheet(
            """
            QDialog {
                background: qlineargradient(x1:0, y1:0, x2:1, y2:1,
                    stop:0 #eef2ff, stop:0.5 #fae8ff, stop:1 #f0fdf4);
                color: #374151;
                font-family: "Microsoft YaHei", "Segoe UI";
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
                color: #6b7280;
                font-weight: 700;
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
                color: #374151;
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
                font-size: 12px;
                font-weight: 800;
                letter-spacing: 1px;
                text-transform: uppercase;
            }
            QPushButton#saveButton {
                min-height: 38px;
                padding: 0 24px;
                border-radius: 13px;
                border: none;
                color: white;
                font-weight: 800;
                background: qlineargradient(x1:0, y1:0, x2:1, y2:1,
                    stop:0 #ec4899, stop:1 #8b5cf6);
            }
            QPushButton#plainButton {
                min-height: 38px;
                padding: 0 20px;
                border-radius: 13px;
                border: 1px solid rgba(0, 0, 0, 18);
                background: rgba(255, 255, 255, 180);
                color: #6b7280;
                font-weight: 700;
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
        header.setStyleSheet(
            "font-size: 24px; font-weight: 900; color: #374151; padding-left: 4px;"
        )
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
                tr("settings.tab.voiceprint"),
                tr("settings.tab.agent"),
            )
        ):
            button = QPushButton(label)
            button.setObjectName("sideTab")
            button.setCursor(Qt.PointingHandCursor)
            button.clicked.connect(lambda checked=False, index=index: self._select_tab(index))
            sidebar_layout.addWidget(button)
            self._tab_buttons.append(button)
        sidebar_layout.addStretch(1)

        self.tabs = QStackedWidget()
        self.tabs.addWidget(_scrollable(self._general_tab()))
        self.tabs.addWidget(_scrollable(self._character_tab()))
        self.tabs.addWidget(_scrollable(self._voice_tab()))
        self.tabs.addWidget(_scrollable(self._voiceprint_tab()))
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

    def showEvent(self, event) -> None:  # type: ignore[override]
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
        opacity_animation.setEasingCurve(QEasingCurve.OutCubic)

        position_animation = QPropertyAnimation(self, b"pos", self)
        position_animation.setDuration(300)
        position_animation.setStartValue(target_pos + QPoint(0, 20))
        position_animation.setEndValue(target_pos)
        position_animation.setEasingCurve(QEasingCurve.OutCubic)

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
        self.background_image = QLineEdit(self._config.desktop.background_image)
        browse_background = QPushButton(self._i18n.t("common.browse"))
        browse_background.setObjectName("plainButton")
        browse_background.clicked.connect(self._browse_background_image)
        background_row = QHBoxLayout()
        background_row.setContentsMargins(0, 0, 0, 0)
        background_row.setSpacing(10)
        background_row.addWidget(self.background_image, 1)
        background_row.addWidget(browse_background)
        background_widget = QWidget()
        background_widget.setLayout(background_row)
        appearance_layout.addRow(_section(self._i18n.t("settings.appearance")), QLabel(""))
        _add_form_row(appearance_layout, self._i18n.t("settings.background_image"), background_widget)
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
        _add_form_row(memory_layout, self._i18n.t("settings.memory_store"), QLabel(self._config.memory.store))
        _add_form_row(memory_layout, self._i18n.t("settings.memory_path"), self.memory_path)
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
        content_layout.addWidget(open_button, 0, Qt.AlignLeft)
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
        _add_form_row(layout, self._i18n.t("settings.speech_start"), self.speech_start_threshold)
        _add_form_row(layout, self._i18n.t("settings.speech_end"), self.speech_end_threshold)
        _add_form_row(layout, self._i18n.t("settings.min_frames"), self.min_speech_frames)
        _add_form_row(layout, self._i18n.t("settings.voice_status"), QLabel(self._i18n.t("settings.voice_status.detail")))
        return tab

    def _voiceprint_tab(self) -> QWidget:
        tab = QWidget()
        layout = QFormLayout(tab)
        layout.setContentsMargins(34, 30, 34, 30)
        _prepare_form(layout, vertical_spacing=16)
        layout.addRow(_section(self._i18n.t("settings.voiceprint")), QLabel(""))
        _add_form_row(layout, self._i18n.t("common.status"), _wrap_label(self._i18n.t("settings.voiceprint.status")))
        _add_form_row(layout, self._i18n.t("common.profile"), _wrap_label(self._i18n.t("settings.voiceprint.profile")))
        _add_form_row(layout, self._i18n.t("common.filter"), _wrap_label(self._i18n.t("settings.voiceprint.filter")))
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
        self.agent_cli_command = QLineEdit(self._config.agent.cli_command)
        self.agent_cli_command.setPlaceholderText(_agent_cli_default_command(str(self.agent_engine.currentData() or "")))
        _add_form_row(mode_layout, self._i18n.t("settings.agent_cli_command"), self.agent_cli_command)
        self.agent_cli_hint = _wrap_label(_agent_cli_command_hint(str(self.agent_engine.currentData() or ""), self._i18n))
        _add_form_row(mode_layout, self._i18n.t("settings.agent_cli_default"), self.agent_cli_hint)
        self.agent_engine.currentIndexChanged.connect(self._sync_agent_cli_hint)
        self.agent_permission_mode = QComboBox()
        self.agent_permission_mode.addItem(self._i18n.t("settings.agent_permission.default"), "default")
        self.agent_permission_mode.addItem(self._i18n.t("settings.agent_permission.plan"), "plan")
        self.agent_permission_mode.addItem(self._i18n.t("settings.agent_permission.edit"), "accept_edits")
        self.agent_permission_mode.addItem(self._i18n.t("settings.agent_permission.auto"), "bypass")
        current_permission = self.agent_permission_mode.findData(self._config.agent.permission_mode)
        self.agent_permission_mode.setCurrentIndex(max(0, current_permission))
        _add_form_row(mode_layout, self._i18n.t("settings.agent_permission_mode"), self.agent_permission_mode)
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

        api_card = _settings_card()
        api_layout = QFormLayout(api_card)
        _prepare_form(api_layout)
        self.agent_cli_platform = QComboBox()
        for name in provider_preset_ids():
            self.agent_cli_platform.addItem(name)
        current_platform = self.agent_cli_platform.findText(self._config.agent.cli_platform)
        self.agent_cli_platform.setCurrentIndex(max(0, current_platform))
        self.agent_cli_platform.currentTextChanged.connect(self._apply_agent_cli_preset)
        self.agent_cli_base_url = QLineEdit(self._config.agent.cli_base_url)
        self.agent_cli_base_url.setPlaceholderText("https://api.anthropic.com")
        self.agent_cli_api_key = QLineEdit(self._config.agent.cli_api_key)
        self.agent_cli_api_key.setEchoMode(QLineEdit.Password)
        self.agent_cli_model = QLineEdit(self._config.agent.cli_model)
        self.agent_cli_heavy_model = QLineEdit(self._config.agent.cli_heavy_model)
        self.agent_cli_balanced_model = QLineEdit(self._config.agent.cli_balanced_model)
        self.agent_cli_light_model = QLineEdit(self._config.agent.cli_light_model)
        self.agent_cli_subagent_model = QLineEdit(self._config.agent.cli_subagent_model)
        self.agent_cli_effort_level = QLineEdit(self._config.agent.cli_effort_level)
        self.agent_cli_effort_level.setPlaceholderText("high")
        api_layout.addRow(_section(self._i18n.t("settings.agent_task_api")), QLabel(""))
        _add_form_row(api_layout, self._i18n.t("settings.agent_cli_platform"), self.agent_cli_platform)
        _add_form_row(api_layout, self._i18n.t("settings.agent_cli_base_url"), self.agent_cli_base_url)
        _add_form_row(api_layout, self._i18n.t("settings.agent_cli_api_key"), self.agent_cli_api_key)
        _add_form_row(api_layout, self._i18n.t("settings.agent_cli_model"), self.agent_cli_model)
        _add_form_row(api_layout, self._i18n.t("settings.agent_cli_heavy_model"), self.agent_cli_heavy_model)
        _add_form_row(api_layout, self._i18n.t("settings.agent_cli_balanced_model"), self.agent_cli_balanced_model)
        _add_form_row(api_layout, self._i18n.t("settings.agent_cli_light_model"), self.agent_cli_light_model)
        _add_form_row(api_layout, self._i18n.t("settings.agent_cli_subagent_model"), self.agent_cli_subagent_model)
        _add_form_row(api_layout, self._i18n.t("settings.agent_cli_effort_level"), self.agent_cli_effort_level)
        test_agent_api = QPushButton(self._i18n.t("settings.agent_cli_test"))
        test_agent_api.setObjectName("plainButton")
        test_agent_api.clicked.connect(self._test_agent_cli_connection)
        _add_form_row(api_layout, self._i18n.t("settings.agent_cli_connection"), test_agent_api)
        _add_form_row(
            api_layout,
            self._i18n.t("settings.agent_task_api_boundary"),
            _wrap_label(self._i18n.t("settings.agent_task_api_boundary.detail")),
        )
        layout.addWidget(api_card)

        workspace_card = _settings_card()
        workspace_layout = QFormLayout(workspace_card)
        _prepare_form(workspace_layout)
        self.agent_workspace_root = QLineEdit(str(self._config.agent.workspace_root))
        browse_workspace = QPushButton(self._i18n.t("common.browse"))
        browse_workspace.setObjectName("plainButton")
        browse_workspace.clicked.connect(self._browse_agent_workspace)
        workspace_row = QHBoxLayout()
        workspace_row.setContentsMargins(0, 0, 0, 0)
        workspace_row.setSpacing(10)
        workspace_row.addWidget(self.agent_workspace_root, 1)
        workspace_row.addWidget(browse_workspace)
        workspace_widget = QWidget()
        workspace_widget.setLayout(workspace_row)
        self.agent_allow_shell = QCheckBox(self._i18n.t("settings.allow_shell"))
        self.agent_allow_shell.setChecked(self._config.agent.allow_shell)
        workspace_layout.addRow(_section(self._i18n.t("settings.workspace")), QLabel(""))
        _add_form_row(workspace_layout, self._i18n.t("settings.authorized_folder"), workspace_widget)
        _add_form_row(workspace_layout, self._i18n.t("settings.shell"), self.agent_allow_shell)
        _add_form_row(
            workspace_layout,
            self._i18n.t("settings.boundary"),
            _wrap_label(self._i18n.t("settings.boundary.detail")),
        )
        layout.addWidget(workspace_card)
        layout.addStretch(1)
        return tab

    def _sync_agent_cli_hint(self) -> None:
        engine = str(self.agent_engine.currentData() or "")
        self.agent_cli_command.setPlaceholderText(_agent_cli_default_command(engine))
        self.agent_cli_hint.setText(_agent_cli_command_hint(engine, self._i18n))

    def _browse_agent_workspace(self) -> None:
        path = QFileDialog.getExistingDirectory(
            self,
            self._i18n.t("settings.choose_workspace"),
            self.agent_workspace_root.text().strip() or str(self._config.agent.workspace_root),
        )
        if path:
            self.agent_workspace_root.setText(path)

    def _apply_agent_cli_preset(self, preset_id: str) -> None:
        preset = get_provider_preset(preset_id)
        if preset is None or preset.preset_id == "custom":
            return
        self.agent_cli_base_url.setText(preset.base_url)
        self.agent_cli_model.setText(preset.default_model)
        self.agent_cli_heavy_model.setText(preset.heavy_model)
        self.agent_cli_balanced_model.setText(preset.balanced_model)
        self.agent_cli_light_model.setText(preset.light_model)
        self.agent_cli_subagent_model.setText(preset.subagent_model)

    def _test_agent_cli_connection(self) -> None:
        result = test_chat_completion_connection(
            base_url=self.agent_cli_base_url.text().strip(),
            api_key=self.agent_cli_api_key.text().strip(),
            model=self.agent_cli_model.text().strip(),
        )
        key = "settings.agent_cli_connection_ok" if result.ok else "settings.agent_cli_connection_failed"
        QMessageBox.information(
            self,
            self._i18n.t("settings.title"),
            self._i18n.t(key, endpoint=result.endpoint, reason=result.reason or str(result.status_code)),
        )

    def _save(self) -> None:
        path = save_config(
            self._config,
            language=str(self.language.currentData() or self._config.app.language),
            character_id=str(self.character_id.currentData() or self._config.companion.character_id),
            user_name=self.user_name.text().strip() or self._config.companion.user_name,
            system_prompt=self.system_prompt.toPlainText().strip()
            or self._config.companion.system_prompt,
            background_image=self.background_image.text().strip(),
            memory_path=self.memory_path.text().strip() or str(self._config.memory.path),
            tts=self.tts.currentText(),
            tts_voice=self.tts_voice.text().strip() or self._config.providers.tts_voice,
            tts_rate=self.tts_rate.text().strip() or self._config.providers.tts_rate,
            tts_pitch=self.tts_pitch.text().strip() or self._config.providers.tts_pitch,
            stt=self.stt.currentText(),
            audio_device_name=str(self.audio_device_name.currentData() or ""),
            vad_aggressiveness=int(self.vad_aggressiveness.currentData() or 0),
            speech_start_threshold=self.speech_start_threshold.value() / 100,
            speech_end_threshold=self.speech_end_threshold.value() / 100,
            min_speech_frames=self.min_speech_frames.value(),
            agent_mode=str(self.agent_mode.currentData() or "chat"),
            agent_engine=str(self.agent_engine.currentData() or "local_tools"),
            agent_workspace_root=self.agent_workspace_root.text().strip()
            or str(self._config.agent.workspace_root),
            agent_allow_shell=self.agent_allow_shell.isChecked(),
            agent_permission_mode=str(self.agent_permission_mode.currentData() or "default"),
            agent_cli_command=self.agent_cli_command.text().strip(),
            agent_cli_platform=self.agent_cli_platform.currentText(),
            agent_cli_base_url=self.agent_cli_base_url.text().strip(),
            agent_cli_api_key=self.agent_cli_api_key.text().strip(),
            agent_cli_model=self.agent_cli_model.text().strip(),
            agent_cli_heavy_model=self.agent_cli_heavy_model.text().strip(),
            agent_cli_balanced_model=self.agent_cli_balanced_model.text().strip(),
            agent_cli_light_model=self.agent_cli_light_model.text().strip(),
            agent_cli_subagent_model=self.agent_cli_subagent_model.text().strip(),
            agent_cli_effort_level=self.agent_cli_effort_level.text().strip(),
        )
        self.settings_saved.emit(
            {
                "background_image": self.background_image.text().strip(),
                "language": str(self.language.currentData() or self._config.app.language),
                "agent_mode": str(self.agent_mode.currentData() or "chat"),
                "agent_engine": str(self.agent_engine.currentData() or "local_tools"),
                "agent_workspace_root": self.agent_workspace_root.text().strip()
                or str(self._config.agent.workspace_root),
                "agent_allow_shell": self.agent_allow_shell.isChecked(),
                "agent_permission_mode": str(self.agent_permission_mode.currentData() or "default"),
                "agent_cli_command": self.agent_cli_command.text().strip(),
                "agent_cli_platform": self.agent_cli_platform.currentText(),
                "agent_cli_base_url": self.agent_cli_base_url.text().strip(),
                "agent_cli_api_key": self.agent_cli_api_key.text().strip(),
                "agent_cli_model": self.agent_cli_model.text().strip(),
                "agent_cli_heavy_model": self.agent_cli_heavy_model.text().strip(),
                "agent_cli_balanced_model": self.agent_cli_balanced_model.text().strip(),
                "agent_cli_light_model": self.agent_cli_light_model.text().strip(),
                "agent_cli_subagent_model": self.agent_cli_subagent_model.text().strip(),
                "agent_cli_effort_level": self.agent_cli_effort_level.text().strip(),
                "config_saved": True,
            }
        )
        if self._config_recovery_card_widget is not None:
            self._config_recovery_card_widget.hide()
        QMessageBox.information(
            self,
            self._i18n.t("settings.title"),
            self._i18n.t("settings.saved", path=path),
        )


def _section(text: str) -> QLabel:
    label = QLabel(text)
    label.setObjectName("sectionTitle")
    return label


def _wrap_label(text: str) -> QLabel:
    label = QLabel(text)
    label.setWordWrap(True)
    return label


def _agent_cli_default_command(engine: str) -> str:
    return default_agent_cli_command(engine)


def _agent_cli_command_hint(engine: str, tr) -> str:
    command = _agent_cli_default_command(engine)
    if command:
        return tr.t("settings.agent_cli_default.detail", command=command)
    return tr.t("settings.agent_cli_default.local_tools")


def _settings_config_recovery_text(config: AppConfig, tr) -> str:
    recovery = config.config_recovery
    reason_text = tr.t(
        {
            "damaged_toml": "main.config_recovery.reason.damaged_toml",
            "read_error": "main.config_recovery.reason.read_error",
            "invalid_root": "main.config_recovery.reason.invalid_root",
            "invalid_section": "main.config_recovery.reason.invalid_section",
        }.get(recovery.reason, "main.config_recovery.reason.unknown")
    )
    lines = [tr.t("main.config_recovery.detail", reason=reason_text)]
    if recovery.source_path:
        lines.append(tr.t("main.config_recovery.path", path=recovery.source_path))
    if recovery.invalid_sections:
        lines.append(
            tr.t(
                "main.config_recovery.sections",
                sections=", ".join(recovery.invalid_sections),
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
    layout.setLabelAlignment(Qt.AlignLeft | Qt.AlignTop)
    layout.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)


def _add_form_row(layout: QFormLayout, label_text: str, field: QWidget) -> None:
    label = QLabel(label_text)
    label.setFixedWidth(120)
    label.setWordWrap(True)
    label.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
    layout.addRow(label, field)


def _scrollable(widget: QWidget) -> QScrollArea:
    area = QScrollArea()
    area.setWidget(widget)
    area.setWidgetResizable(True)
    area.setFrameShape(QFrame.NoFrame)
    area.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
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
        self.value_label.setStyleSheet("color:#6b7280; font-family:Consolas; font-size:12px;")
        top.addWidget(self.value_label)
        layout.addLayout(top)
        self.slider = QSlider(Qt.Horizontal)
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
            label.setStyleSheet("color:#9ca3af; font-size:11px;")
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
