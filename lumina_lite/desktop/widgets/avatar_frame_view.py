from __future__ import annotations

from PySide6.QtCore import QAbstractAnimation, QEasingCurve, QPointF, Qt, QVariantAnimation, Signal
from PySide6.QtGui import QMouseEvent, QPainter, QPaintEvent, QPixmap, QWheelEvent
from PySide6.QtWidgets import QWidget

MIN_AVATAR_SCALE = 0.1
MAX_AVATAR_SCALE = 5.0
WHEEL_SCALE_FACTOR = 1.1


class AvatarFrameView(QWidget):
    view_transform_changed = Signal()

    def __init__(
        self,
        *,
        minimum_size: tuple[int, int] = (340, 500),
        allow_drag: bool = False,
        allow_wheel_zoom: bool = False,
        allow_double_click_reset: bool = True,
    ) -> None:
        super().__init__()
        self._pixmap = QPixmap()
        self._previous_pixmap = QPixmap()
        self._anchor_x = 0.5
        self._anchor_y = 1.0
        self._previous_anchor_x = 0.5
        self._previous_anchor_y = 1.0
        self._transition_progress = 1.0
        self._transition_animation = QVariantAnimation(self)
        self._transition_animation.setStartValue(0.0)
        self._transition_animation.setEndValue(1.0)
        self._transition_animation.setEasingCurve(QEasingCurve.Type.InOutCubic)
        self._transition_animation.valueChanged.connect(self._set_transition_progress)
        self._transition_animation.finished.connect(self._finish_transition)
        self._offset = QPointF(0, 0)
        self._drag_start: QPointF | None = None
        self._drag_origin = QPointF(0, 0)
        self._scale = 1.0
        self._allow_drag = allow_drag
        self._allow_wheel_zoom = allow_wheel_zoom
        self._allow_double_click_reset = allow_double_click_reset
        self.setMinimumSize(*minimum_size)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        if allow_drag:
            self.setCursor(Qt.CursorShape.OpenHandCursor)

    def set_frame(self, pixmap: QPixmap, anchor_x: float, anchor_y: float) -> None:
        self._pixmap = pixmap
        self._anchor_x = clamp_unit(anchor_x)
        self._anchor_y = clamp_unit(anchor_y)
        self.update()

    def transition_to_frame(
        self,
        pixmap: QPixmap,
        anchor_x: float,
        anchor_y: float,
        *,
        duration_ms: int,
    ) -> None:
        if (
            duration_ms <= 0
            or self._pixmap.isNull()
            or pixmap.isNull()
            or self._pixmap.cacheKey() == pixmap.cacheKey()
        ):
            self._transition_animation.stop()
            self._previous_pixmap = QPixmap()
            self._transition_progress = 1.0
            self.set_frame(pixmap, anchor_x, anchor_y)
            return

        self._transition_animation.stop()
        self._previous_pixmap = self._pixmap
        self._previous_anchor_x = self._anchor_x
        self._previous_anchor_y = self._anchor_y
        self._pixmap = pixmap
        self._anchor_x = clamp_unit(anchor_x)
        self._anchor_y = clamp_unit(anchor_y)
        self._transition_progress = 0.0
        self._transition_animation.setDuration(duration_ms)
        self._transition_animation.start()
        self.update()

    def transition_is_active(self) -> bool:
        return self._transition_animation.state() == QAbstractAnimation.State.Running

    def reset_view_transform(self) -> None:
        self._offset = QPointF(0, 0)
        self._scale = 1.0
        self.update()
        self.view_transform_changed.emit()

    def set_view_transform(self, *, offset_x: float = 0.0, offset_y: float = 0.0, scale: float = 1.0) -> None:
        self._offset = QPointF(offset_x, offset_y)
        self._scale = min(MAX_AVATAR_SCALE, max(MIN_AVATAR_SCALE, scale))
        self.update()

    def view_transform(self) -> dict[str, float]:
        return {
            "offset_x": self._offset.x(),
            "offset_y": self._offset.y(),
            "scale": self._scale,
        }

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        if self._pixmap.isNull() and self._previous_pixmap.isNull():
            return

        margin = 10
        available_w = max(1, self.width() - margin * 2)
        available_h = max(1, self.height() - margin * 2)
        if not self._previous_pixmap.isNull() and self._transition_progress < 1.0:
            painter.setOpacity(1.0 - self._transition_progress)
            self._draw_pixmap(
                painter,
                self._previous_pixmap,
                self._previous_anchor_x,
                self._previous_anchor_y,
                margin,
                available_w,
                available_h,
            )
        if self._pixmap.isNull():
            return
        painter.setOpacity(self._transition_progress)
        self._draw_pixmap(
            painter,
            self._pixmap,
            self._anchor_x,
            self._anchor_y,
            margin,
            available_w,
            available_h,
        )

    def _draw_pixmap(
        self,
        painter: QPainter,
        pixmap: QPixmap,
        anchor_x: float,
        anchor_y: float,
        margin: int,
        available_w: int,
        available_h: int,
    ) -> None:
        scale = min(
            available_w / max(1, pixmap.width()),
            available_h / max(1, pixmap.height()),
        )
        draw_w = max(1, round(pixmap.width() * scale * self._scale))
        draw_h = max(1, round(pixmap.height() * scale * self._scale))

        target_x = margin + available_w * anchor_x + self._offset.x()
        target_y = margin + available_h * anchor_y + self._offset.y()
        draw_x = round(target_x - draw_w * anchor_x)
        draw_y = round(target_y - draw_h * anchor_y)
        painter.drawPixmap(draw_x, draw_y, draw_w, draw_h, pixmap)

    def _set_transition_progress(self, value: object) -> None:
        self._transition_progress = clamp_unit(float_or_default(value, 0.0))
        self.update()

    def _finish_transition(self) -> None:
        self._transition_progress = 1.0
        self._previous_pixmap = QPixmap()
        self.update()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if self._allow_drag and event.button() == Qt.MouseButton.LeftButton:
            self._drag_start = event.position()
            self._drag_origin = QPointF(self._offset)
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._allow_drag and self._drag_start is not None:
            self._offset = self._drag_origin + (event.position() - self._drag_start)
            self.update()
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if self._allow_drag and event.button() == Qt.MouseButton.LeftButton:
            self._drag_start = None
            self.setCursor(Qt.CursorShape.OpenHandCursor)
            self.view_transform_changed.emit()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def wheelEvent(self, event: QWheelEvent) -> None:
        if not self._allow_wheel_zoom:
            super().wheelEvent(event)
            return
        steps = event.angleDelta().y() / 120
        if steps == 0:
            super().wheelEvent(event)
            return
        old_scale = self._scale
        factor = WHEEL_SCALE_FACTOR ** steps
        self._scale = min(MAX_AVATAR_SCALE, max(MIN_AVATAR_SCALE, self._scale * factor))
        if self._scale != old_scale:
            anchor = QPointF(self.width() * self._anchor_x, self.height() * self._anchor_y)
            cursor = event.position()
            self._offset = cursor - (cursor - anchor - self._offset) * (self._scale / old_scale) - anchor
            self.update()
            self.view_transform_changed.emit()
        event.accept()

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:
        if self._allow_double_click_reset and (self._allow_drag or self._allow_wheel_zoom):
            self.reset_view_transform()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)


def parse_anchor(raw: object) -> tuple[float, float]:
    if not isinstance(raw, dict):
        return 0.5, 1.0
    return clamp_unit(float_or_default(raw.get("x"), 0.5)), clamp_unit(
        float_or_default(raw.get("y"), 1.0)
    )


def float_or_default(raw: object, default: float) -> float:
    if not isinstance(raw, (int, float, str)):
        return default
    try:
        return float(raw)
    except (TypeError, ValueError):
        return default


def clamp_unit(value: float) -> float:
    return min(1.0, max(0.0, value))
