from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFormLayout,
    QFrame,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QTabWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from lumina_lite.avatar.registry import list_avatar_characters
from lumina_lite.config.models import AppConfig
from lumina_lite.config.writer import save_config
from lumina_lite.providers.stt.audio_capture import list_input_devices


PRESET_PROVIDERS = {
    "pollinations": "https://gen.pollinations.ai/v1",
    "deepseek": "https://api.deepseek.com/v1",
    "openai": "https://api.openai.com/v1",
    "anthropic": "https://api.anthropic.com/v1",
    "google": "https://generativelanguage.googleapis.com/v1beta/openai/",
    "siliconflow": "https://api.siliconflow.cn/v1",
    "custom": "",
}


FREE_MODE = "free_tier"
CUSTOM_MODE = "custom_provider"


class SettingsDialog(QDialog):
    def __init__(self, *, config: AppConfig, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Lumina Settings")
        self._config = config
        self._build_ui()
        self._fit_to_parent()

    def set_initial_tab(self, tab_id: str) -> None:
        index = {
            "general": 0,
            "character": 1,
            "voice": 2,
            "llm": 3,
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
            QTabWidget::pane {
                border: 1px solid rgba(255, 255, 255, 150);
                border-radius: 22px;
                background: rgba(255, 255, 255, 175);
                top: -1px;
            }
            QTabBar::tab {
                padding: 11px 18px;
                margin-right: 6px;
                border-radius: 15px;
                color: #6b7280;
                font-weight: 650;
                background: rgba(255, 255, 255, 90);
            }
            QTabBar::tab:selected {
                color: white;
                background: qlineargradient(x1:0, y1:0, x2:1, y2:1,
                    stop:0 #f472b6, stop:1 #db2777);
            }
            QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox {
                min-height: 34px;
                border-radius: 12px;
                border: 1px solid rgba(236, 72, 153, 55);
                background: rgba(255, 255, 255, 150);
                padding: 4px 10px;
                color: #374151;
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
            """
        )
        root = QVBoxLayout(self)
        root.setContentsMargins(22, 18, 22, 16)
        root.setSpacing(12)

        header = QLabel("Lumina  Settings")
        header.setStyleSheet(
            "font-size: 24px; font-weight: 900; color: #374151; padding-left: 4px;"
        )
        root.addWidget(header)

        self.tabs = QTabWidget()
        self.tabs.addTab(_scrollable(self._general_tab()), "General")
        self.tabs.addTab(_scrollable(self._character_tab()), "Character")
        self.tabs.addTab(_scrollable(self._voice_tab()), "Voice")
        self.tabs.addTab(_scrollable(self._llm_tab()), "LLM")
        root.addWidget(self.tabs, 1)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        close_button = QPushButton("Close")
        close_button.setObjectName("plainButton")
        close_button.clicked.connect(self.accept)
        save_button = QPushButton("Save")
        save_button.setObjectName("saveButton")
        save_button.clicked.connect(self._save)
        buttons.addWidget(close_button)
        buttons.addWidget(save_button)
        root.addLayout(buttons)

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

    def _general_tab(self) -> QWidget:
        tab = QWidget()
        layout = QFormLayout(tab)
        layout.setContentsMargins(34, 30, 34, 30)
        layout.setVerticalSpacing(16)
        self.user_name = QLineEdit(self._config.companion.user_name)
        self.memory_path = QLineEdit(str(self._config.memory.path))
        self.background_image = QLineEdit(self._config.desktop.background_image)
        browse_background = QPushButton("Browse")
        browse_background.setObjectName("plainButton")
        browse_background.clicked.connect(self._browse_background_image)
        background_row = QHBoxLayout()
        background_row.addWidget(self.background_image, 1)
        background_row.addWidget(browse_background)
        background_widget = QWidget()
        background_widget.setLayout(background_row)
        layout.addRow(_section("Profile"), QLabel(""))
        layout.addRow("User Name", self.user_name)
        layout.addRow("Background Image", background_widget)
        layout.addRow(_section("Memory"), QLabel(""))
        layout.addRow("Memory Store", QLabel(self._config.memory.store))
        layout.addRow("Memory Path", self.memory_path)
        return tab

    def _character_tab(self) -> QWidget:
        tab = QWidget()
        layout = QFormLayout(tab)
        layout.setContentsMargins(34, 30, 34, 30)
        layout.setVerticalSpacing(16)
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
        layout.addRow(_section("Character"), QLabel(""))
        layout.addRow("Current Character", self.character_id)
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
        layout.addRow("System Prompt", self.system_prompt)
        layout.addRow("Switching", _wrap_label("保存后重启生效。新增人物时，把角色目录放到 assets/characters，并提供 avatar.json。"))
        return tab

    def _browse_background_image(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "选择背景图片",
            "",
            "Images (*.png *.jpg *.jpeg *.webp *.bmp)",
        )
        if path:
            self.background_image.setText(path)

    def _voice_tab(self) -> QWidget:
        tab = QWidget()
        layout = QFormLayout(tab)
        layout.setContentsMargins(34, 30, 34, 30)
        layout.setVerticalSpacing(16)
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
        self.audio_device_name.addItem("系统默认麦克风", "")
        devices = list_input_devices()
        for device in devices:
            self.audio_device_name.addItem(
                f"{device.name} ({device.hostapi}, {device.channels}ch)",
                device.name,
            )
        if not devices:
            self.audio_device_name.addItem("未检测到输入设备", "")
        current_device_index = self.audio_device_name.findData(self._config.audio.device_name)
        if current_device_index < 0 and self._config.audio.device_name:
            self.audio_device_name.addItem(
                f"{self._config.audio.device_name} (当前未检测到)",
                self._config.audio.device_name,
            )
            current_device_index = self.audio_device_name.count() - 1
        if current_device_index >= 0:
            self.audio_device_name.setCurrentIndex(current_device_index)
        self.speech_start_threshold = _double_spin(0.1, 1.0, 0.05, self._config.audio.speech_start_threshold)
        self.speech_end_threshold = _double_spin(0.07, 1.0, 0.05, self._config.audio.speech_end_threshold)
        self.min_speech_frames = QSpinBox()
        self.min_speech_frames.setRange(5, 100)
        self.min_speech_frames.setValue(self._config.audio.min_speech_frames)
        layout.addRow(_section("Voice"), QLabel(""))
        layout.addRow("TTS Provider", self.tts)
        layout.addRow("TTS Voice", self.tts_voice)
        layout.addRow("TTS Rate", self.tts_rate)
        layout.addRow("TTS Pitch", self.tts_pitch)
        layout.addRow("STT Provider", self.stt)
        layout.addRow("Input Device", self.audio_device_name)
        layout.addRow("Speech Start", self.speech_start_threshold)
        layout.addRow("Speech End", self.speech_end_threshold)
        layout.addRow("Min Frames", self.min_speech_frames)
        layout.addRow("Voice Status", QLabel("选择系统默认麦克风通常最稳，保存后重启生效。"))
        return tab

    def _llm_tab(self) -> QWidget:
        tab = QWidget()
        outer = QVBoxLayout(tab)
        outer.setContentsMargins(24, 22, 24, 22)
        outer.setSpacing(14)

        status_card = _card()
        status_layout = QFormLayout(status_card)
        mode_text = "Free Tier / no key" if not self._config.providers.llm_api_key else "Custom / keyed"
        endpoint_text = (
            "https://text.pollinations.ai/openai"
            if not self._config.providers.llm_api_key
            else f"{self._config.providers.llm_base_url.rstrip('/')}/chat/completions"
        )
        status_layout.addRow(_section("Provider Status"), QLabel(""))
        status_layout.addRow("Current Provider", QLabel(self._config.providers.llm))
        status_layout.addRow("Mode", QLabel(mode_text))
        status_layout.addRow("Model", QLabel(self._config.providers.llm_model))
        status_layout.addRow("Endpoint", _wrap_label(endpoint_text))
        outer.addWidget(status_card)

        mode_card = _card()
        mode_layout = QFormLayout(mode_card)
        self.llm_mode = QComboBox()
        self.llm_mode.addItem("Free Tier", FREE_MODE)
        self.llm_mode.addItem("Custom Provider", CUSTOM_MODE)
        self.llm_mode.setCurrentIndex(
            1 if self._config.providers.llm_mode == CUSTOM_MODE else 0
        )
        self.llm_mode.currentIndexChanged.connect(self._sync_llm_mode)

        self.llm = QComboBox()
        self.llm.addItems(["pollinations", "echo"])
        self.llm.setCurrentText(self._config.providers.llm)
        self.llm_platform = QComboBox()
        for name in PRESET_PROVIDERS:
            self.llm_platform.addItem(name)
        self.llm_platform.setCurrentText(self._config.providers.llm_platform)
        self.llm_platform.currentTextChanged.connect(self._apply_platform_preset)
        self.llm_model = QLineEdit(self._config.providers.llm_model)
        self.llm_base_url = QLineEdit(self._config.providers.llm_base_url)
        self.llm_api_key = QLineEdit(self._config.providers.llm_api_key)
        self.llm_api_key.setEchoMode(QLineEdit.Password)
        self.thinking_enabled = QCheckBox("Enable DeepSeek thinking mode")
        self.thinking_enabled.setChecked(self._config.providers.llm_thinking_enabled)

        mode_layout.addRow(_section("Provider"), QLabel(""))
        mode_layout.addRow("Mode", self.llm_mode)
        mode_layout.addRow("Provider", self.llm)
        mode_layout.addRow("Platform Preset", self.llm_platform)
        mode_layout.addRow("Model", self.llm_model)
        mode_layout.addRow("Base URL", self.llm_base_url)
        mode_layout.addRow("API Key", self.llm_api_key)
        mode_layout.addRow("Thinking", self.thinking_enabled)
        outer.addWidget(mode_card)

        params_card = _card()
        params = QFormLayout(params_card)
        self.temperature = _double_spin(0, 2, 0.1, self._config.providers.llm_temperature)
        self.top_p = _double_spin(0, 1, 0.05, self._config.providers.llm_top_p)
        self.presence_penalty = _double_spin(
            0, 2, 0.1, self._config.providers.llm_presence_penalty
        )
        self.frequency_penalty = _double_spin(
            0, 2, 0.1, self._config.providers.llm_frequency_penalty
        )
        params.addRow(_section("Cognitive Parameters"), QLabel(""))
        params.addRow("Creativity (Temperature)", self.temperature)
        params.addRow("Top P", self.top_p)
        params.addRow("Presence Penalty", self.presence_penalty)
        params.addRow("Frequency Penalty", self.frequency_penalty)
        outer.addWidget(params_card)

        context_card = _card()
        context = QFormLayout(context_card)
        self.history_limit = QSpinBox()
        self.history_limit.setRange(5, 50)
        self.history_limit.setValue(self._config.memory.recent_turn_limit)
        self.overflow_strategy = QComboBox()
        self.overflow_strategy.addItems(["slide", "reset"])
        self.overflow_strategy.setCurrentText(self._config.memory.overflow_strategy)
        context.addRow(_section("Memory Management"), QLabel(""))
        context.addRow("Context Window", self.history_limit)
        context.addRow("Overflow Strategy", self.overflow_strategy)
        outer.addWidget(context_card)
        outer.addStretch(1)

        self._sync_llm_mode()
        return tab

    def _sync_llm_mode(self) -> None:
        free_mode = self.llm_mode.currentData() == FREE_MODE
        if free_mode:
            self.llm.setCurrentText("pollinations")
            self.llm_platform.setCurrentText("pollinations")
            self.llm_model.setText(self.llm_model.text().strip() or "openai-fast")
        self.llm_platform.setEnabled(not free_mode)
        self.llm_base_url.setEnabled(not free_mode)
        self.llm_api_key.setEnabled(not free_mode)
        self.thinking_enabled.setEnabled(not free_mode)

    def _apply_platform_preset(self, platform: str) -> None:
        if self.llm_mode.currentData() == FREE_MODE:
            return
        preset = PRESET_PROVIDERS.get(platform, "")
        if preset:
            self.llm_base_url.setText(preset)

    def _save(self) -> None:
        mode = str(self.llm_mode.currentData())
        llm_api_key = "" if mode == FREE_MODE else self.llm_api_key.text().strip()
        llm_base_url = (
            "https://gen.pollinations.ai/v1"
            if mode == FREE_MODE
            else self.llm_base_url.text().strip() or self._config.providers.llm_base_url
        )
        path = save_config(
            self._config,
            character_id=str(self.character_id.currentData() or self._config.companion.character_id),
            user_name=self.user_name.text().strip() or self._config.companion.user_name,
            system_prompt=self.system_prompt.toPlainText().strip()
            or self._config.companion.system_prompt,
            background_image=self.background_image.text().strip(),
            memory_path=self.memory_path.text().strip() or str(self._config.memory.path),
            llm=self.llm.currentText(),
            llm_model=self.llm_model.text().strip() or self._config.providers.llm_model,
            llm_base_url=llm_base_url,
            llm_api_key=llm_api_key,
            recent_turn_limit=self.history_limit.value(),
            overflow_strategy=self.overflow_strategy.currentText(),
            llm_mode=mode,
            llm_platform=self.llm_platform.currentText(),
            llm_temperature=self.temperature.value(),
            llm_top_p=self.top_p.value(),
            llm_presence_penalty=self.presence_penalty.value(),
            llm_frequency_penalty=self.frequency_penalty.value(),
            llm_thinking_enabled=self.thinking_enabled.isChecked(),
            tts=self.tts.currentText(),
            tts_voice=self.tts_voice.text().strip() or self._config.providers.tts_voice,
            tts_rate=self.tts_rate.text().strip() or self._config.providers.tts_rate,
            tts_pitch=self.tts_pitch.text().strip() or self._config.providers.tts_pitch,
            stt=self.stt.currentText(),
            audio_device_name=str(self.audio_device_name.currentData() or ""),
            speech_start_threshold=self.speech_start_threshold.value(),
            speech_end_threshold=self.speech_end_threshold.value(),
            min_speech_frames=self.min_speech_frames.value(),
        )
        QMessageBox.information(self, "Settings", f"已保存到 {path}，重启后生效。")


def _section(text: str) -> QLabel:
    label = QLabel(text)
    label.setObjectName("sectionTitle")
    return label


def _wrap_label(text: str) -> QLabel:
    label = QLabel(text)
    label.setWordWrap(True)
    return label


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


def _card() -> QFrame:
    frame = QFrame()
    frame.setStyleSheet(
        """
        QFrame {
            background: rgba(255, 255, 255, 120);
            border: 1px solid rgba(255, 255, 255, 135);
            border-radius: 18px;
        }
        """
    )
    return frame


def _double_spin(low: float, high: float, step: float, value: float) -> QDoubleSpinBox:
    spin = QDoubleSpinBox()
    spin.setRange(low, high)
    spin.setSingleStep(step)
    spin.setDecimals(2)
    spin.setValue(value)
    return spin
