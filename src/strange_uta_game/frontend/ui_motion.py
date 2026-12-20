"""界面动效只改变绘制结果，页面、焦点和按钮状态同步生效。"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from math import hypot

from PyQt6.QtCore import (
    QAbstractAnimation,
    QEasingCurve,
    QEvent,
    QPoint,
    QPointF,
    QPropertyAnimation,
    QRect,
    QRectF,
    Qt,
    QTimer,
    QVariantAnimation,
)
from PyQt6.QtGui import QColor, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap
from PyQt6.QtWidgets import QApplication, QPushButton, QStyle, QWidget
from qfluentwidgets import (
    DropDownPushButton,
    PrimaryPushButton,
    PrimaryToolButton,
    PushButton,
    ToolButton,
    themeColor,
)

from .theme import theme

_PAGE_DURATION_MS = 200


def can_animate(widget: QWidget) -> bool:
    return bool(
        widget.isVisible()
        and widget.isEnabled()
        and widget.updatesEnabled()
        and not widget.window().isMinimized()
        and widget.style().styleHint(QStyle.StyleHint.SH_Widget_Animate, None, widget)
    )


def sync_indicator(owner: QWidget, motion) -> None:
    """让 Fluent 侧栏和设置页签的指示条与页面同时到位。"""
    # ScaleSlideAnimation 每次启动都会恢复 600 ms。按比例缩短当前组，
    # 保留 Fluent 自己的两段伸缩曲线、选中态和完成信号。
    group = motion.currentAni
    duration = group.duration()
    if group.state() != QAbstractAnimation.State.Running or duration <= 0:
        return
    if not can_animate(owner):
        group.setCurrentTime(duration)
    elif duration > _PAGE_DURATION_MS:
        for step in group.findChildren(QPropertyAnimation):
            step.setDuration(round(step.duration() * _PAGE_DURATION_MS / duration))


def _capture(surface: QWidget) -> QPixmap:
    # 透明页单独 grab 会把父级半透明面板替换成 Window 色。只渲染窗口中
    # 对应的矩形，保留真实底色和设备像素比，不读取桌面或其他窗口。
    window = surface.window()
    return window.grab(QRect(surface.mapTo(window, QPoint()), surface.size()))


def _layer_on(surface: QWidget) -> _TransitionLayer | None:
    return surface.findChild(
        _TransitionLayer, options=Qt.FindChildOption.FindDirectChildrenOnly
    )


@contextmanager
def transition(
    surface: QWidget,
    direction: int | None = None,
    *,
    orientation: Qt.Orientation = Qt.Orientation.Horizontal,
    origin: QWidget | None = None,
) -> Iterator[None]:
    """沿导航排列方向切页，正值从下方或右侧进入。切换明暗时从触发控件展开。"""
    if (
        direction == 0
        or not can_animate(surface)
        or surface.size().isEmpty()
        or (origin is not None and not origin.isVisible())
    ):
        yield
        return

    # 宿主可能在切到设置页后立即指定子页。父级待取帧时合并为一次切换，
    # 已在播放时先撤掉父级遮罩，避免子页把父级的旧快照当作目标画面。
    ancestor = surface
    while not ancestor.isWindow():
        ancestor = ancestor.parentWidget()
        outer = _layer_on(ancestor)
        if outer is not None and outer.isVisible():
            if outer._pending.isActive():
                yield
                return
            outer.stop()
            break

    layer = _layer_on(surface) or _TransitionLayer(surface)
    # 连续点击时从屏幕上的合成帧接续，不能闪回上一次的目标页。
    was_dark = theme.is_dark
    outgoing = layer.current_frame()
    layer.stop()
    yield
    if outgoing.isNull() or not can_animate(surface):
        return
    if direction and theme.is_dark != was_dark:
        return
    center = None
    if origin is not None and theme.is_dark != was_dark:
        center = origin.mapTo(surface, origin.rect().center())
    layer.play(outgoing, direction, orientation, center)


_INPUT_EVENTS = {
    QEvent.Type.MouseButtonPress,
    QEvent.Type.MouseButtonDblClick,
    QEvent.Type.Wheel,
    QEvent.Type.KeyPress,
    QEvent.Type.TouchBegin,
    QEvent.Type.DragEnter,
}
_CANCEL_EVENTS = {
    QEvent.Type.Hide,
    QEvent.Type.Resize,
    QEvent.Type.DevicePixelRatioChange,
    QEvent.Type.EnabledChange,
    QEvent.Type.LanguageChange,
}


class _TransitionLayer(QWidget):
    """覆盖当前页面的短暂快照，不参与布局、不接收输入。"""

    def __init__(self, surface: QWidget):
        super().__init__(surface)
        self.hide()
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self._old = self._new = QPixmap()
        self._slide = QPointF()
        self._center: QPoint | None = None
        self._pending = QTimer(self)
        self._pending.setSingleShot(True)
        self._pending.timeout.connect(self._capture_target)
        self.motion = QVariantAnimation(self)
        self.motion.setStartValue(0.0)
        self.motion.setEndValue(1.0)
        self.motion.valueChanged.connect(self._repaint)
        self.motion.finished.connect(self.stop)
        theme.changing.connect(self.stop)

    def _repaint(self, _value: float) -> None:
        self.update()

    def current_frame(self) -> QPixmap:
        if self._pending.isActive():
            return self._old
        return self.grab() if self.isVisible() else _capture(self.parentWidget())

    def play(
        self,
        old: QPixmap,
        direction: int | None,
        orientation: Qt.Orientation,
        center: QPoint | None,
    ) -> None:
        self._old = old
        self._center = center
        self.setGeometry(self.parentWidget().rect())
        self._slide = QPointF()
        if center is not None:
            self._radius = hypot(
                max(center.x(), self.width() - center.x()),
                max(center.y(), self.height() - center.y()),
            )
            self.motion.setDuration(260)
        elif direction:
            vertical = orientation == Qt.Orientation.Vertical
            span = self.height() if vertical else self.width()
            distance = min(48.0, span * 0.035) * (1 if direction > 0 else -1)
            self._slide = QPointF(0, distance) if vertical else QPointF(distance, 0)
            self.motion.setDuration(_PAGE_DURATION_MS)
        else:
            self.motion.setDuration(160)
        self.show()
        self.raise_()
        # 仅过渡期间观察子控件输入，避免给常态播放和宿主增加全局事件开销。
        QApplication.instance().installEventFilter(self)
        # 先保留原画面，下一轮事件再抓目标。让本次操作里的定位、滚动和
        # 延迟布局先完成，连续跳转也不用渲染被跳过的中间页。
        self._pending.start(0)

    def _capture_target(self) -> None:
        surface = self.parentWidget()
        if not can_animate(surface):
            self.stop()
            return
        self.hide()
        if surface.layout() is not None:
            surface.layout().activate()
        incoming = _capture(surface)
        if (
            incoming.isNull()
            or incoming.size() != self._old.size()
            or incoming.devicePixelRatio() != self._old.devicePixelRatio()
        ):
            self.stop()
            return
        self._new = incoming
        self.show()
        self.raise_()
        self.motion.start()

    def stop(self) -> None:
        if self._old.isNull():
            return
        self._pending.stop()
        self.motion.stop()
        QApplication.instance().removeEventFilter(self)
        self.hide()
        self._old = self._new = QPixmap()

    def eventFilter(self, obj, event) -> bool:  # noqa: N802
        kind = event.type()
        if kind in _INPUT_EVENTS and isinstance(obj, QWidget):
            surface = self.parentWidget()
            if obj is surface or surface.isAncestorOf(obj):
                self.stop()
        elif kind in _CANCEL_EVENTS and obj is self.parentWidget():
            self.stop()
        return False

    @staticmethod
    def _smoothstep(t: float) -> float:
        t = max(0.0, min(1.0, t))
        return t * t * (3 - 2 * t)

    def _slide_offset(self, fraction: float) -> QPointF:
        # 先对齐物理像素，再回到绘制坐标，避免分数缩放下文字出现半像素抖动。
        dpr = self._new.devicePixelRatio()
        return QPointF((self._slide * (fraction * dpr)).toPoint()) / dpr

    def paintEvent(self, event) -> None:  # noqa: N802
        t = self.motion.currentValue()
        with QPainter(self) as painter:
            if self._new.isNull() or not t:
                painter.drawPixmap(0, 0, self._old)
                return
            if self._slide.isNull():
                painter.drawPixmap(0, 0, self._old)
                if self._center is not None:
                    # 深浅两帧叠加时中段文字会融入灰底。用圆形裁切保留两侧对比度。
                    radius = self._radius * t * (2 - t)
                    reveal = QPainterPath()
                    reveal.addEllipse(QPointF(self._center), radius, radius)
                    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
                    painter.setClipPath(reveal)
                else:
                    painter.setOpacity(self._smoothstep(t))
                painter.drawPixmap(0, 0, self._new)
                return

            # 错开淡出和淡入，减少两页密集文字的重影。
            leaving = 1 - self._smoothstep(t / 0.36)
            entering = self._smoothstep((t - 0.12) / 0.36)
            offset = self._slide_offset((1 - t) ** 2)
            if entering < 1:
                painter.fillRect(self.rect(), theme.bg_primary)
            elif not offset.isNull():
                # 后半段新页已不透明，只需补滑动露出的窄边。
                x, y = offset.x(), offset.y()
                if y:
                    edge = QRectF(
                        0, 0 if y > 0 else self.height() + y, self.width(), abs(y)
                    )
                else:
                    edge = QRectF(
                        0 if x > 0 else self.width() + x, 0, abs(x), self.height()
                    )
                painter.fillRect(edge, theme.bg_primary)
            if leaving:
                painter.setOpacity(leaving)
                painter.drawPixmap(self._slide_offset(-t), self._old)
            if entering:
                painter.setOpacity(entering)
                painter.drawPixmap(offset, self._new)


class FeedbackMotion(QVariantAnimation):
    """0..1 的局部反馈，进出时从当前帧原地反向。"""

    def __init__(self, owner: QWidget, duration: int = 110):
        super().__init__(owner)
        self.setDuration(duration)
        self.setEasingCurve(QEasingCurve.Type.InOutSine)
        self.setStartValue(0.0)
        self.setEndValue(1.0)
        self.valueChanged.connect(self._repaint)

    def _repaint(self, _value: float) -> None:
        self.parent().update()

    def set_active(self, active: bool, *, animate: bool = True) -> None:
        target = self.duration() if active else 0
        if (
            self.currentTime() == target
            or not animate
            or not can_animate(self.parent())
        ):
            self.stop()
            self.setCurrentTime(target)
            return
        self.setDirection(
            QAbstractAnimation.Direction.Forward
            if active
            else QAbstractAnimation.Direction.Backward
        )
        if self.state() != QAbstractAnimation.State.Running:
            self.start()


class DropHighlight(QWidget):
    """拖入文件时标出实际接收区域，空闲时不参与编辑器的逐帧绘制。"""

    def __init__(self, target: QWidget):
        super().__init__(target)
        self.hide()
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self._motion = FeedbackMotion(self, 140)
        self._motion.finished.connect(self._hide_if_idle)

    def set_active(self, active: bool) -> None:
        target = self.parentWidget()
        active = active and target.isVisible() and target.isEnabled()
        if active:
            self.setGeometry(target.rect())
            target.installEventFilter(self)
            self.show()
            self.raise_()
        self._motion.set_active(active)
        self._hide_if_idle()

    def _hide_if_idle(self) -> None:
        if (
            self._motion.state() == QAbstractAnimation.State.Stopped
            and not self._motion.currentTime()
        ):
            self.parentWidget().removeEventFilter(self)
            self.hide()

    def eventFilter(self, obj, event) -> bool:  # noqa: N802
        if event.type() == QEvent.Type.Resize:
            self.setGeometry(obj.rect())
        elif event.type() in (QEvent.Type.Hide, QEvent.Type.EnabledChange):
            self._motion.set_active(False, animate=False)
            self._hide_if_idle()
        return False

    def paintEvent(self, event) -> None:  # noqa: N802
        amount = self._motion.currentValue()
        tint = themeColor()
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            tint.setAlpha(round(235 * amount))
            painter.setPen(QPen(tint, 1 + amount))
            tint.setAlpha(round(22 * amount))
            painter.setBrush(tint)
            painter.drawRoundedRect(QRectF(self.rect()).adjusted(1, 1, -1, -1), 7, 7)


class HoverMotion:
    """首次进入时才创建动画。隐藏或禁用后清除悬停状态。"""

    _hover: FeedbackMotion | None = None

    def _set_hover(self, active: bool, *, animate: bool = True) -> None:
        if self._hover is None:
            if not active:
                return
            self._hover = FeedbackMotion(self)
        self._hover.set_active(active, animate=animate)

    def hover_progress(self) -> float:
        return self._hover.currentValue() if self._hover is not None else 0.0

    def enterEvent(self, event) -> None:  # noqa: N802
        super().enterEvent(event)
        self._set_hover(self.isEnabled())

    def leaveEvent(self, event) -> None:  # noqa: N802
        super().leaveEvent(event)
        self._set_hover(False)

    def hideEvent(self, event) -> None:  # noqa: N802
        self._set_hover(False, animate=False)
        super().hideEvent(event)

    def changeEvent(self, event) -> None:  # noqa: N802
        super().changeEvent(event)
        if event.type() == QEvent.Type.EnabledChange:
            self._set_hover(self.isEnabled() and self.isVisible() and self.underMouse())


class _ButtonFeedback(HoverMotion):
    def paintEvent(self, event) -> None:  # noqa: N802
        super().paintEvent(event)
        amount = self.hover_progress()
        pressed = self.isDown()
        if not self.isEnabled() or not (pressed or amount):
            return
        if isinstance(self, QPushButton) and self.isFlat():
            return

        # 保留 Fluent 绘制的文字、图标、焦点和禁用态。按下只压暗上沿，
        # 不移动按钮本身，避免工具栏和播放控件在连续操作时抖动。
        primary = isinstance(self, (PrimaryPushButton, PrimaryToolButton))
        rect = QRectF(self.rect()).adjusted(0.75, 0.75, -0.75, -0.75)
        surface = QLinearGradient(rect.topLeft(), rect.bottomLeft())
        if pressed:
            tint = QColor(0, 0, 0, 50 if theme.is_dark else 32)
            surface.setColorAt(0, tint)
            surface.setColorAt(0.45, QColor(0, 0, 0, 5))
        else:
            tint = QColor(Qt.GlobalColor.white) if primary else themeColor()
            tint.setAlpha(round((44 if primary else 24) * amount))
            surface.setColorAt(0, tint)
            tint.setAlpha(0)
            surface.setColorAt(0.82, tint)
            tint.setAlpha(round((80 if primary else 110) * amount))
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setPen(QPen(tint, 1.0))
            painter.setBrush(surface)
            painter.drawRoundedRect(rect, 5, 5)


class ActionButton(_ButtonFeedback, PushButton):
    """普通操作。"""


class PrimaryActionButton(_ButtonFeedback, PrimaryPushButton):
    """主操作。"""


class DropDownActionButton(_ButtonFeedback, DropDownPushButton):
    """工具栏菜单。"""


class ActionToolButton(_ButtonFeedback, ToolButton):
    """图标按钮。"""


class PrimaryActionToolButton(_ButtonFeedback, PrimaryToolButton):
    """主图标按钮。"""
