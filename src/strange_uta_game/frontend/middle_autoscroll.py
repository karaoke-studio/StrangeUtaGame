"""Browser-style middle-button autoscroll for every vertically scrollable view.

One application event filter serves the whole program, standalone or embedded:

- Middle click (press and release without moving): autoscroll mode. A marker
  shows where the button went down; the view scrolls faster the further the
  pointer moves from it, with a dead zone around it. Any click, the wheel or a
  key press ends it (Esc ends it without doing anything else).
- Middle press and drag: scrolls while the button is held; releasing ends it.

The view scrolled is the nearest ancestor of the widget under the pointer that
can scroll vertically: a ``QAbstractScrollArea`` whose viewport contains the
widget (qfluentwidgets ``ScrollArea`` / ``SmoothScrollArea`` included), or a
custom-painted widget that implements the protocol below.

Custom widgets opt in with two methods::

    def autoscroll_can_scroll(self) -> bool: ...
    def autoscroll_scroll_by(self, pixels: float) -> None: ...

Widgets that use the middle button themselves opt out with
:func:`exclude_from_middle_autoscroll`, which also covers their children.
"""

from __future__ import annotations

import time

from PyQt6 import sip
from PyQt6.QtCore import QEvent, QObject, QPoint, QPointF, QRectF, Qt, QTimer
from PyQt6.QtGui import (
    QColor,
    QCursor,
    QGuiApplication,
    QPainter,
    QPainterPath,
    QPixmap,
)
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QAbstractScrollArea,
    QApplication,
    QLineEdit,
    QPlainTextEdit,
    QScrollBar,
    QTextEdit,
    QWidget,
)

__all__ = [
    "DEAD_ZONE",
    "OPT_OUT_PROPERTY",
    "exclude_from_middle_autoscroll",
    "install_middle_autoscroll",
    "middle_autoscroller",
]

OPT_OUT_PROPERTY = "middleButtonAutoScroll"
DEAD_ZONE = 10  # px around the anchor where the view stays still
SPEED = 8.0  # px/s of scrolling per px of distance past the dead zone
MAX_SPEED = 12_000.0
CLICK_TIME = 0.3  # grace before a button no longer held counts as released elsewhere
CLICK_MOVE = 6  # a middle press that moved further than this is a drag, not a click
TICK_MS = 8

_MOUSE_PRESSES = frozenset((QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonDblClick))
_MODIFIER_KEYS = frozenset((
    Qt.Key.Key_Shift, Qt.Key.Key_Control, Qt.Key.Key_Meta, Qt.Key.Key_Alt,
    Qt.Key.Key_AltGr, Qt.Key.Key_CapsLock, Qt.Key.Key_NumLock,
))


def exclude_from_middle_autoscroll(widget: QWidget) -> QWidget:
    """Leave middle presses on ``widget`` (and its children) to the widget itself."""

    widget.setProperty(OPT_OUT_PROPERTY, False)
    return widget


def _paint_anchor(painter: QPainter, size: float, up: bool, down: bool) -> None:
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(QColor(0, 0, 0, 110))
    painter.setBrush(QColor(255, 255, 255, 235))
    painter.drawEllipse(QRectF(0.5, 0.5, size - 1, size - 1))
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(60, 60, 60))
    middle = size / 2
    for direction, shown in ((-1, up), (1, down)):
        if not shown:
            continue
        tip = middle + direction * size * 0.32
        base = middle + direction * size * 0.14
        half = size * 0.14
        arrow = QPainterPath(QPointF(middle, tip))
        arrow.lineTo(middle - half, base)
        arrow.lineTo(middle + half, base)
        arrow.closeSubpath()
        painter.drawPath(arrow)
    painter.drawEllipse(QPointF(middle, middle), size * 0.06, size * 0.06)


class _Anchor(QWidget):
    """The round marker with up/down arrows shown where the middle button went down."""

    SIZE = 28

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setFixedSize(self.SIZE, self.SIZE)

    def paintEvent(self, _event) -> None:  # noqa: N802
        painter = QPainter(self)
        _paint_anchor(painter, self.SIZE, True, True)
        painter.end()


class _AreaTarget:
    """A ``QAbstractScrollArea`` scrolled through its vertical scrollbar."""

    def __init__(self, area: QAbstractScrollArea) -> None:
        self.widget = area
        self._carry = 0.0

    def can_scroll(self) -> bool:
        bar = self.widget.verticalScrollBar()
        return bar.maximum() > bar.minimum()

    def _smooth_helpers(self):
        """qfluentwidgets' overlay bars and wheel engines that mirror the real bar."""

        bar = self.widget.verticalScrollBar()
        for child in self.widget.children():
            if getattr(child, "partnerBar", None) is bar:
                yield child
            elif hasattr(child, "smoothMoveTimer") and getattr(child, "orient", None) == Qt.Orientation.Vertical:
                yield child

    def begin(self) -> None:
        # A wheel animation still running would fight the scrolling.
        for helper in self._smooth_helpers():
            animation = getattr(helper, "ani", None)
            if animation is not None:
                animation.stop()
            timer = getattr(helper, "smoothMoveTimer", None)
            if timer is not None:
                timer.stop()
                queue = getattr(helper, "stepsLeftQueue", None)
                if queue is not None:
                    queue.clear()

    def end(self) -> None:
        # SmoothScrollBar accumulates wheel steps from its own copy of the value.
        value = self.widget.verticalScrollBar().value()
        for helper in self._smooth_helpers():
            reset = getattr(helper, "resetValue", None)
            if callable(reset):
                reset(value)

    def _unit_pixels(self) -> float:
        view = self.widget
        if (isinstance(view, QAbstractItemView)
                and view.verticalScrollMode() == QAbstractItemView.ScrollMode.ScrollPerItem):
            row = view.sizeHintForRow(0) if view.model() is not None else -1
            return float(row if row > 0 else 20)
        return 1.0

    def scroll_by(self, pixels: float) -> None:
        self._carry += pixels / self._unit_pixels()
        step = int(self._carry)
        if step:
            self._carry -= step
            bar = self.widget.verticalScrollBar()
            bar.setValue(bar.value() + step)


class _CustomTarget:
    """A custom-painted widget implementing ``autoscroll_scroll_by``."""

    def __init__(self, widget: QWidget) -> None:
        self.widget = widget

    def can_scroll(self) -> bool:
        return bool(self.widget.autoscroll_can_scroll())

    def begin(self) -> None:
        pass

    def end(self) -> None:
        pass

    def scroll_by(self, pixels: float) -> None:
        self.widget.autoscroll_scroll_by(pixels)


def _is_custom_target(widget: QWidget) -> bool:
    return callable(getattr(widget, "autoscroll_scroll_by", None)) and callable(
        getattr(widget, "autoscroll_can_scroll", None)
    )


def _pastes_on_middle_click(widget: QWidget) -> bool:
    """X11/Wayland paste the selection on a middle click into editable text."""

    clipboard = QGuiApplication.clipboard()
    if clipboard is None or not clipboard.supportsSelection():
        return False
    if isinstance(widget, QLineEdit):
        return not widget.isReadOnly()
    if isinstance(widget, (QTextEdit, QPlainTextEdit)):
        return not widget.isReadOnly()
    return False


class MiddleAutoScroller(QObject):
    """The application event filter driving middle-button autoscroll."""

    def __init__(self, app: QApplication) -> None:
        super().__init__(app)
        self._target: _AreaTarget | _CustomTarget | None = None
        self._anchor = QPoint()
        self._pressed_at = 0.0
        self._last_tick = 0.0
        self._sticky = False
        self._moved = False
        self._direction = 0
        self._marker: _Anchor | None = None
        self._cursors: dict[int, QCursor] = {}
        self._swallow_releases: set[Qt.MouseButton] = set()
        self._swallow_context_menu = False
        self._timer = QTimer(self)
        self._timer.setInterval(TICK_MS)
        self._timer.timeout.connect(self._tick)
        app.installEventFilter(self)

    @property
    def active(self) -> bool:
        return self._target is not None

    @property
    def target_widget(self) -> QWidget | None:
        return None if self._target is None else self._target.widget

    # ---- finding what to scroll ----

    def target_for(self, widget: QObject):
        """The nearest vertically scrollable view around ``widget``, or None."""

        if not isinstance(widget, QWidget) or isinstance(widget, QScrollBar):
            return None
        if _pastes_on_middle_click(widget):
            return None
        child: QWidget | None = None
        current: QWidget | None = widget
        while current is not None:
            if current.property(OPT_OUT_PROPERTY) is False:
                return None
            if child is not None and _pastes_on_middle_click(current):
                return None  # e.g. the viewport of an editable QTextEdit
            if _is_custom_target(current):
                target = _CustomTarget(current)
                if current.isVisible() and target.can_scroll():
                    return target
            elif (isinstance(current, QAbstractScrollArea) and child is not None
                  and child is current.viewport() and current.isVisible()):
                target = _AreaTarget(current)
                if target.can_scroll():
                    return target
            if current.isWindow():
                break
            child, current = current, current.parentWidget()
        return None

    # ---- event filter ----

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # noqa: N802
        kind = event.type()
        if self._target is not None:
            return self._event_while_active(kind, event)
        if self._swallow_releases or self._swallow_context_menu:
            swallowed = self._swallow_after_stop(kind, event)
            if swallowed is not None:
                return swallowed
        if kind == QEvent.Type.MouseButtonPress and event.button() == Qt.MouseButton.MiddleButton:
            target = self.target_for(watched)
            if target is not None:
                self.start(target, event.globalPosition().toPoint())
                return True
        return False

    def _swallow_after_stop(self, kind: QEvent.Type, event: QEvent) -> bool | None:
        """Eat the rest of the click that ended autoscroll; None when unrelated."""

        if kind == QEvent.Type.MouseButtonRelease and event.button() in self._swallow_releases:
            self._swallow_releases.discard(event.button())
            return True
        if kind == QEvent.Type.ContextMenu and self._swallow_context_menu:
            if event.reason() == event.Reason.Mouse:
                self._swallow_context_menu = False
                return True
            return None
        if kind == QEvent.Type.MouseButtonPress:
            # A new click: whatever was left over is stale.
            self._swallow_releases.clear()
            self._swallow_context_menu = False
        return None

    def _event_while_active(self, kind: QEvent.Type, event: QEvent) -> bool:
        if kind == QEvent.Type.MouseMove:
            self._note_movement(event.globalPosition().toPoint())
            return True  # no hover or drag behaviour underneath while scrolling
        if kind == QEvent.Type.MouseButtonRelease:
            if event.button() == Qt.MouseButton.MiddleButton and not self._sticky:
                if self._moved:
                    self.stop()  # a drag: releasing the button ends it
                else:
                    self._sticky = True  # a plain middle click: keep scrolling
            return True
        if kind in _MOUSE_PRESSES:
            # The click that ends autoscroll does nothing else, as in browsers.
            self.stop()
            if kind == QEvent.Type.MouseButtonPress:
                self._swallow_releases.add(event.button())
                self._swallow_context_menu = event.button() == Qt.MouseButton.RightButton
            return True
        if kind == QEvent.Type.ContextMenu:
            return True
        if kind == QEvent.Type.Wheel:
            self.stop()
            return False
        if kind == QEvent.Type.ShortcutOverride:
            if event.key() == Qt.Key.Key_Escape:
                event.accept()  # deliver Esc as a key press to us, not to shortcuts
                return True
            if event.key() not in _MODIFIER_KEYS:
                self.stop()
            return False
        if kind == QEvent.Type.KeyPress:
            if event.key() == Qt.Key.Key_Escape:
                self.stop()
                return True
            if event.key() not in _MODIFIER_KEYS:
                self.stop()
            return False
        return False

    # ---- lifecycle ----

    def start(self, target, anchor: QPoint) -> None:
        self.stop()
        self._target = target
        self._anchor = QPoint(anchor)
        self._pressed_at = self._last_tick = time.monotonic()
        self._sticky = self._moved = False
        self._direction = 0
        target.begin()
        window = target.widget.window()
        self._marker = _Anchor(window)
        self._marker.move(window.mapFromGlobal(anchor) - QPoint(_Anchor.SIZE // 2, _Anchor.SIZE // 2))
        self._marker.show()
        self._marker.raise_()
        QGuiApplication.setOverrideCursor(self._cursor_for(0))
        self._timer.start()

    def stop(self) -> None:
        target = self._target
        if target is None:
            return
        self._target = None
        self._timer.stop()
        if not sip.isdeleted(target.widget):
            target.end()
        if self._marker is not None and not sip.isdeleted(self._marker):
            self._marker.hide()
            self._marker.deleteLater()
        self._marker = None
        QGuiApplication.restoreOverrideCursor()

    # ---- cursor ----

    def _cursor_for(self, direction: int) -> QCursor:
        cursor = self._cursors.get(direction)
        if cursor is None:
            screen = QGuiApplication.primaryScreen()
            ratio = screen.devicePixelRatio() if screen is not None else 1.0
            size = 28
            pixmap = QPixmap(int(size * ratio), int(size * ratio))
            pixmap.setDevicePixelRatio(ratio)
            pixmap.fill(Qt.GlobalColor.transparent)
            painter = QPainter(pixmap)
            _paint_anchor(painter, size, direction <= 0, direction >= 0)
            painter.end()
            cursor = QCursor(pixmap, size // 2, size // 2)
            self._cursors[direction] = cursor
        return cursor

    def _set_direction(self, direction: int) -> None:
        if direction != self._direction:
            self._direction = direction
            QGuiApplication.changeOverrideCursor(self._cursor_for(direction))

    # ---- scrolling ----

    def _cursor(self) -> QPoint:
        return QCursor.pos()

    def _note_movement(self, position: QPoint) -> None:
        delta = position - self._anchor
        if abs(delta.x()) > CLICK_MOVE or abs(delta.y()) > CLICK_MOVE:
            self._moved = True

    def _window_active(self, window: QWidget) -> bool:
        return QApplication.activeWindow() is window or QApplication.activePopupWidget() is window

    def _tick(self) -> None:
        target = self._target
        if target is None:
            return
        widget = target.widget
        if sip.isdeleted(widget):
            self.stop()
            return
        now = time.monotonic()
        held = bool(QGuiApplication.mouseButtons() & Qt.MouseButton.MiddleButton)
        released_elsewhere = not self._sticky and not held and self._pressed_at + CLICK_TIME < now
        if not widget.isVisible() or not self._window_active(widget.window()) or released_elsewhere:
            self.stop()
            return
        elapsed, self._last_tick = now - self._last_tick, now
        position = self._cursor()
        self._note_movement(position)
        offset = position.y() - self._anchor.y()
        distance = abs(offset) - DEAD_ZONE
        if distance <= 0:
            self._set_direction(0)
            return
        direction = 1 if offset > 0 else -1
        self._set_direction(direction)
        speed = min(MAX_SPEED, distance * SPEED)
        target.scroll_by(speed * elapsed * direction)


def install_middle_autoscroll(app: QApplication | None = None) -> MiddleAutoScroller | None:
    """Install the application-wide autoscroll filter once; returns it."""

    app = app or QApplication.instance()
    if not isinstance(app, QApplication):
        return None
    existing = getattr(app, "_sug_middle_autoscroller", None)
    if isinstance(existing, MiddleAutoScroller) and not sip.isdeleted(existing):
        return existing
    scroller = MiddleAutoScroller(app)
    app._sug_middle_autoscroller = scroller
    return scroller


def middle_autoscroller() -> MiddleAutoScroller | None:
    """The installed filter, installing it if needed."""

    return install_middle_autoscroll()
