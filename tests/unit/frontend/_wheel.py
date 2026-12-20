"""为控件构造带设备位移和滚动阶段的 Qt 输入事件。"""

from PyQt6.QtCore import QPoint, QPointF, Qt
from PyQt6.QtGui import QNativeGestureEvent, QPointingDevice, QWheelEvent


def wheel_event(
    *,
    pixels=(0, 0),
    angle=(0, 0),
    modifiers=Qt.KeyboardModifier.NoModifier,
    phase=Qt.ScrollPhase.NoScrollPhase,
    x=250.0,
    inverted=False,
):
    pos = QPointF(x, 60)
    event = QWheelEvent(
        pos,
        pos,
        QPoint(*pixels),
        QPoint(*angle),
        Qt.MouseButton.NoButton,
        modifiers,
        phase,
        inverted,
    )
    event.ignore()
    return event


def pinch_event(widget, value, *, x=250.0, kind=Qt.NativeGestureType.ZoomNativeGesture):
    pos = QPointF(x, 60)
    return QNativeGestureEvent(
        kind,
        QPointingDevice.primaryPointingDevice(),
        2,
        pos,
        pos,
        widget.mapToGlobal(pos),
        value,
        QPointF(),
    )
