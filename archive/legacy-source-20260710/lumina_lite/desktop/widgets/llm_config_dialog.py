from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import QEasingCurve, QPoint, QPropertyAnimation, Qt
from PySide6.QtWidgets import (
    QCheckBox,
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
    QSlider,
    QVBoxLayout,
    QWidget,
)

from lumina_lite.config.models import AppConfig
from lumina_lite.config.connection_test import test_chat_completion_connection
from lumina_lite.config.llm_presets import get_provider_preset, provider_preset_ids
from lumina_lite.config.writer import save_config
from lumina_lite.desktop.i18n import translator


FREE_MODE = "free_tier"
CUSTOM_MODE = "custom_provider"


class LlmConfigDialog(QDialog):
    def __init__(
        self,
        *,
        config: AppConfig,
        on_reset_context: Callable[[], None] | None = None,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._config = config
        self._i18n = translator(config.app.language)
        self._on_reset_context = on_reset_context
        self._opening_animation_started = False
        self._opening_animations: list[QPropertyAnimation] = []
        self.setWindowTitle(self._i18n.t("llm.title"))
        self._build_ui()
        self._fit_to_parent()

    def _build_ui(self) -> None:
        self.setStyleSheet(
            """
            QDialog {
                background: qlineargradient(x1:0, y1:0, x2:1, y2:1,
                    stop:0 rgba(255, 255, 255, 235), stop:1 rgba(248, 250, 252, 245));
                color: #374151;
                font-family: "Microsoft YaHei", "Segoe UI";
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
                font-size: 18px;
                font-weight: 900;
            }
            QLabel#subtitle {
                color: #6b7280;
                font-size: 12px;
                font-weight: 600;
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
                font-size: 12px;
                font-weight: 800;
                letter-spacing: 1px;
                text-transform: uppercase;
            }
            QLineEdit, QComboBox {
                min-height: 34px;
                border-radius: 12px;
                border: 1px solid rgba(236, 72, 153, 55);
                background: rgba(255, 255, 255, 180);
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
            QPushButton#plainButton {
                min-height: 38px;
                padding: 0 20px;
                border-radius: 13px;
                border: 1px solid rgba(0, 0, 0, 18);
                background: rgba(255, 255, 255, 210);
                color: #6b7280;
                font-weight: 700;
            }
            QPushButton#saveButton {
                min-height: 38px;
                padding: 0 22px;
                border-radius: 13px;
                border: none;
                color: white;
                font-weight: 850;
                background: qlineargradient(x1:0, y1:0, x2:1, y2:1,
                    stop:0 #ec4899, stop:1 #8b5cf6);
            }
            QFrame#segmented {
                background: rgba(243, 244, 246, 190);
                border: 1px solid rgba(255, 255, 255, 160);
                border-radius: 14px;
            }
            QPushButton#segmentButton {
                min-height: 36px;
                border: none;
                border-radius: 11px;
                color: #6b7280;
                font-weight: 800;
                background: transparent;
            }
            QPushButton#segmentButton[active="true"] {
                color: white;
                background: qlineargradient(x1:0, y1:0, x2:1, y2:1,
                    stop:0 #ec4899, stop:1 #8b5cf6);
            }
            QPushButton#overflowButton {
                min-height: 58px;
                border-radius: 14px;
                border: 1px solid rgba(139, 92, 246, 60);
                background: rgba(255, 255, 255, 170);
                color: #4b5563;
                font-weight: 850;
            }
            QPushButton#overflowButton[active="true"] {
                color: white;
                background: qlineargradient(x1:0, y1:0, x2:1, y2:1,
                    stop:0 #ec4899, stop:1 #8b5cf6);
            }
            QPushButton#resetContextButton {
                min-height: 36px;
                border-radius: 12px;
                border: 1px solid rgba(139, 92, 246, 70);
                background: rgba(139, 92, 246, 22);
                color: #7c3aed;
                font-weight: 800;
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
        title = QLabel(tr("llm.title"))
        title.setObjectName("title")
        subtitle = QLabel(tr("llm.subtitle"))
        subtitle.setObjectName("subtitle")
        title_stack.addWidget(title)
        title_stack.addWidget(subtitle)
        header_layout.addWidget(icon)
        header_layout.addLayout(title_stack)
        header_layout.addStretch(1)
        root.addWidget(header)

        scroll_area = QScrollArea()
        scroll_area.setWidgetResizable(True)
        scroll_area.setFrameShape(QFrame.NoFrame)
        scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        body_widget = QWidget()
        body = QVBoxLayout(body_widget)
        body.setContentsMargins(24, 22, 24, 22)
        body.setSpacing(14)
        scroll_area.setWidget(body_widget)
        root.addWidget(scroll_area, 1)

        status_card = _card()
        status_layout = QFormLayout(status_card)
        mode_text = tr("llm.free_mode") if not self._config.providers.llm_api_key else tr("llm.custom_mode")
        endpoint_text = (
            "https://text.pollinations.ai/openai"
            if not self._config.providers.llm_api_key
            else f"{self._config.providers.llm_base_url.rstrip('/')}/chat/completions"
        )
        status_layout.addRow(_section(tr("llm.provider_status")), QLabel(""))
        status_layout.addRow(tr("llm.current_provider"), QLabel(self._config.providers.llm))
        status_layout.addRow(tr("llm.mode"), QLabel(mode_text))
        status_layout.addRow(tr("llm.model"), QLabel(self._config.providers.llm_model))
        status_layout.addRow(tr("llm.endpoint"), _wrap_label(endpoint_text))
        body.addWidget(status_card)

        provider_card = _card()
        provider_layout = QVBoxLayout(provider_card)
        provider_layout.setContentsMargins(16, 14, 16, 16)
        provider_layout.setSpacing(12)
        provider_layout.addWidget(_section(tr("llm.provider")))
        self._llm_mode = (
            CUSTOM_MODE if self._config.providers.llm_mode == CUSTOM_MODE else FREE_MODE
        )
        provider_toggle = QFrame()
        provider_toggle.setObjectName("segmented")
        provider_toggle_layout = QHBoxLayout(provider_toggle)
        provider_toggle_layout.setContentsMargins(4, 4, 4, 4)
        provider_toggle_layout.setSpacing(4)
        self.free_mode_button = QPushButton("Pollinations")
        self.custom_mode_button = QPushButton(tr("llm.custom_pro"))
        self.free_mode_button.setObjectName("segmentButton")
        self.custom_mode_button.setObjectName("segmentButton")
        self.free_mode_button.clicked.connect(lambda: self._set_llm_mode(FREE_MODE))
        self.custom_mode_button.clicked.connect(lambda: self._set_llm_mode(CUSTOM_MODE))
        provider_toggle_layout.addWidget(self.free_mode_button)
        provider_toggle_layout.addWidget(self.custom_mode_button)
        provider_layout.addWidget(provider_toggle)

        provider_form = QFormLayout()
        self.llm = QComboBox()
        self.llm.addItems(["pollinations", "echo"])
        self.llm.setCurrentText(self._config.providers.llm)
        self.llm_platform = QComboBox()
        for name in provider_preset_ids():
            self.llm_platform.addItem(name)
        self.llm_platform.setCurrentText(self._config.providers.llm_platform)
        self.llm_platform.currentTextChanged.connect(self._apply_platform_preset)
        self.llm_model = QLineEdit(self._config.providers.llm_model)
        self.llm_base_url = QLineEdit(self._config.providers.llm_base_url)
        self.llm_api_key = QLineEdit(self._config.providers.llm_api_key)
        self.llm_api_key.setEchoMode(QLineEdit.Password)
        self.thinking_enabled = QCheckBox(tr("llm.enable_thinking"))
        self.thinking_enabled.setChecked(self._config.providers.llm_thinking_enabled)
        provider_form.addRow(tr("llm.provider"), self.llm)
        provider_form.addRow(tr("llm.platform_preset"), self.llm_platform)
        provider_form.addRow(tr("llm.model"), self.llm_model)
        provider_form.addRow(tr("llm.base_url"), self.llm_base_url)
        provider_form.addRow(tr("llm.api_key"), self.llm_api_key)
        provider_form.addRow(tr("llm.thinking"), self.thinking_enabled)
        test_connection = QPushButton(tr("llm.test_connection"))
        test_connection.setObjectName("plainButton")
        test_connection.clicked.connect(self._test_connection)
        provider_form.addRow(tr("llm.connection"), test_connection)
        provider_layout.addLayout(provider_form)
        body.addWidget(provider_card)

        context_card = _card()
        context = QVBoxLayout(context_card)
        context.setContentsMargins(16, 14, 16, 16)
        context.setSpacing(10)
        context.addWidget(_section(tr("llm.memory_management")))
        self.history_limit, self.history_limit_value = _int_slider_row(
            context,
            tr("llm.context_window"),
            low=5,
            high=50,
            value=self._config.memory.recent_turn_limit,
            suffix=tr("llm.turns_suffix"),
        )
        self._overflow_strategy = (
            self._config.memory.overflow_strategy
            if self._config.memory.overflow_strategy in {"slide", "reset"}
            else "slide"
        )
        overflow_grid = QHBoxLayout()
        overflow_grid.setSpacing(10)
        self.slide_overflow_button = QPushButton(tr("llm.slide"))
        self.reset_overflow_button = QPushButton(tr("llm.reset"))
        for button in (self.slide_overflow_button, self.reset_overflow_button):
            button.setObjectName("overflowButton")
        self.slide_overflow_button.clicked.connect(lambda: self._set_overflow_strategy("slide"))
        self.reset_overflow_button.clicked.connect(lambda: self._set_overflow_strategy("reset"))
        overflow_grid.addWidget(self.slide_overflow_button)
        overflow_grid.addWidget(self.reset_overflow_button)
        context.addLayout(overflow_grid)
        self.overflow_info = QLabel()
        self.overflow_info.setWordWrap(True)
        self.overflow_info.setStyleSheet("color:#6b7280; font-size:12px;")
        context.addWidget(self.overflow_info)
        reset_context = QPushButton(tr("llm.reset_context"))
        reset_context.setObjectName("resetContextButton")
        reset_context.clicked.connect(self._reset_session_context)
        context.addWidget(reset_context)
        body.addWidget(context_card)

        footer = QHBoxLayout()
        footer.setContentsMargins(24, 0, 24, 22)
        footer.addStretch(1)
        cancel = QPushButton(tr("common.cancel"))
        cancel.setObjectName("plainButton")
        cancel.clicked.connect(self.reject)
        save = QPushButton(tr("llm.save"))
        save.setObjectName("saveButton")
        save.clicked.connect(self._save)
        footer.addWidget(cancel)
        footer.addWidget(save)
        root.addLayout(footer)
        self._sync_llm_mode()
        self._sync_overflow_strategy()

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
        target_pos = self._position_inside_parent()
        self.setWindowOpacity(0.0)
        self.move(target_pos + QPoint(0, 20))
        opacity_animation = QPropertyAnimation(self, b"windowOpacity", self)
        opacity_animation.setDuration(300)
        opacity_animation.setStartValue(0.0)
        opacity_animation.setEndValue(1.0)
        opacity_animation.setEasingCurve(QEasingCurve.OutBack)
        position_animation = QPropertyAnimation(self, b"pos", self)
        position_animation.setDuration(300)
        position_animation.setStartValue(target_pos + QPoint(0, 20))
        position_animation.setEndValue(target_pos)
        position_animation.setEasingCurve(QEasingCurve.OutBack)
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

    def _sync_llm_mode(self) -> None:
        free_mode = self._llm_mode == FREE_MODE
        if free_mode:
            self.llm.setCurrentText("pollinations")
            self.llm_platform.setCurrentText("pollinations")
            self.llm_model.setText(self.llm_model.text().strip() or "openai-fast")
        self.llm_platform.setEnabled(not free_mode)
        self.llm_base_url.setEnabled(not free_mode)
        self.llm_api_key.setEnabled(not free_mode)
        self.thinking_enabled.setEnabled(not free_mode)
        for button, active in (
            (self.free_mode_button, free_mode),
            (self.custom_mode_button, not free_mode),
        ):
            button.setProperty("active", active)
            button.style().unpolish(button)
            button.style().polish(button)
            button.update()

    def _set_llm_mode(self, mode: str) -> None:
        self._llm_mode = CUSTOM_MODE if mode == CUSTOM_MODE else FREE_MODE
        self._sync_llm_mode()

    def _apply_platform_preset(self, platform: str) -> None:
        if self._llm_mode == FREE_MODE:
            return
        preset = get_provider_preset(platform)
        if preset is not None and preset.base_url:
            self.llm_base_url.setText(preset.base_url)
            if preset.default_model:
                self.llm_model.setText(preset.default_model)

    def _set_overflow_strategy(self, strategy: str) -> None:
        self._overflow_strategy = "reset" if strategy == "reset" else "slide"
        self._sync_overflow_strategy()

    def _sync_overflow_strategy(self) -> None:
        slide_active = self._overflow_strategy == "slide"
        for button, active in (
            (self.slide_overflow_button, slide_active),
            (self.reset_overflow_button, not slide_active),
        ):
            button.setProperty("active", active)
            button.style().unpolish(button)
            button.style().polish(button)
            button.update()
        self.overflow_info.setText(
            self._i18n.t("llm.slide_info")
            if slide_active
            else self._i18n.t("llm.reset_info")
        )

    def _reset_session_context(self) -> None:
        if self._on_reset_context is None:
            QMessageBox.information(self, self._i18n.t("llm.title"), self._i18n.t("llm.reset_unsupported"))
            return
        self._on_reset_context()
        QMessageBox.information(self, self._i18n.t("llm.title"), self._i18n.t("llm.context_cleared"))

    def _test_connection(self) -> None:
        result = test_chat_completion_connection(
            base_url=self.llm_base_url.text().strip() or "https://gen.pollinations.ai/v1",
            api_key=self.llm_api_key.text().strip(),
            model=self.llm_model.text().strip() or "openai-fast",
        )
        key = "llm.connection_ok" if result.ok else "llm.connection_failed"
        QMessageBox.information(
            self,
            self._i18n.t("llm.title"),
            self._i18n.t(key, endpoint=result.endpoint, reason=result.reason or str(result.status_code)),
        )

    def _save(self) -> None:
        mode = self._llm_mode
        llm_api_key = "" if mode == FREE_MODE else self.llm_api_key.text().strip()
        llm_base_url = (
            "https://gen.pollinations.ai/v1"
            if mode == FREE_MODE
            else self.llm_base_url.text().strip() or self._config.providers.llm_base_url
        )
        path = save_config(
            self._config,
            user_name=self._config.companion.user_name,
            memory_path=str(self._config.memory.path),
            llm=self.llm.currentText(),
            llm_model=self.llm_model.text().strip() or self._config.providers.llm_model,
            llm_base_url=llm_base_url,
            llm_api_key=llm_api_key,
            recent_turn_limit=self.history_limit.value(),
            overflow_strategy=self._overflow_strategy,
            llm_mode=mode,
            llm_platform=self.llm_platform.currentText(),
            llm_thinking_enabled=self.thinking_enabled.isChecked(),
        )
        QMessageBox.information(self, self._i18n.t("llm.title"), self._i18n.t("llm.saved", path=path))


def _section(text: str) -> QLabel:
    label = QLabel(text)
    label.setObjectName("sectionTitle")
    return label


def _wrap_label(text: str) -> QLabel:
    label = QLabel(text)
    label.setWordWrap(True)
    return label


def _card() -> QFrame:
    frame = QFrame()
    frame.setObjectName("card")
    return frame


def _int_slider_row(
    parent: QVBoxLayout,
    label_text: str,
    *,
    low: int,
    high: int,
    value: int,
    suffix: str = "",
) -> tuple[QSlider, QLabel]:
    row = QHBoxLayout()
    label = QLabel(label_text)
    label.setStyleSheet("font-weight:700; color:#374151;")
    value_label = QLabel(f"{value}{suffix}")
    value_label.setStyleSheet("font-weight:850; color:#7c3aed;")
    row.addWidget(label)
    row.addStretch(1)
    row.addWidget(value_label)
    parent.addLayout(row)
    slider = QSlider(Qt.Horizontal)
    slider.setRange(low, high)
    slider.setValue(value)
    slider.valueChanged.connect(lambda raw: value_label.setText(f"{raw}{suffix}"))
    parent.addWidget(slider)
    return slider, value_label
