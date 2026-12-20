"""编辑器的 macOS 触控板滚动。每个控件独立记录手势方向和未满一格的位移。"""

from __future__ import annotations

import math
import sys

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QInputDevice, QWheelEvent

IS_MACOS = sys.platform == "darwin"
PIXELS_PER_STEP = 40.0


def is_trackpad_scroll(event: QWheelEvent) -> bool:
    # Qt Cocoa 也会给普通鼠标滚轮估算 pixelDelta，带刻度、无阶段的鼠标事件仍按格处理。
    return IS_MACOS and (
        event.phase() != Qt.ScrollPhase.NoScrollPhase
        or event.deviceType() == QInputDevice.DeviceType.TouchPad
        or (event.angleDelta().isNull() and not event.pixelDelta().isNull())
    )


class ScrollGesture:
    """按第一次有效位移锁定主轴，惯性滚动沿用同一方向。"""

    def __init__(self) -> None:
        self._horizontal: bool | None = None

    def reset(self) -> None:
        self._horizontal = None

    def pixels(self, event: QWheelEvent) -> tuple[float, float]:
        phase = event.phase()
        if phase in (Qt.ScrollPhase.ScrollBegin, Qt.ScrollPhase.NoScrollPhase):
            self.reset()

        # Qt 已按系统的自然滚动设置处理方向。
        delta = event.pixelDelta()
        if delta.isNull():
            angle = event.angleDelta()
            dx = angle.x() * PIXELS_PER_STEP / 120
            dy = angle.y() * PIXELS_PER_STEP / 120
        else:
            dx, dy = delta.x(), delta.y()

        if self._horizontal is None and (dx or dy):
            self._horizontal = abs(dx) > abs(dy)
        result = (dx, 0.0) if self._horizontal else (0.0, dy)
        if phase in (Qt.ScrollPhase.ScrollEnd, Qt.ScrollPhase.NoScrollPhase):
            self.reset()
        return result


class WheelSteps:
    """滑块和字号按格调整，手指离开后不再随惯性改变数值。"""

    def __init__(self) -> None:
        self._scroll = ScrollGesture()
        self._remainder = 0.0

    def steps(self, event: QWheelEvent) -> int | None:
        if not is_trackpad_scroll(event):
            self._remainder = 0.0
            angle = event.angleDelta()
            delta = angle.y() or angle.x()
            if not delta:
                return None
            return 1 if delta > 0 else -1

        phase = event.phase()
        if phase == Qt.ScrollPhase.ScrollMomentum:
            return 0
        dx, dy = self._scroll.pixels(event)
        pixels = dx or dy
        if phase == Qt.ScrollPhase.ScrollBegin or pixels * self._remainder < 0:
            self._remainder = 0.0
        total = self._remainder + pixels
        steps = math.trunc(total / PIXELS_PER_STEP)
        self._remainder = (
            0.0
            if phase == Qt.ScrollPhase.ScrollEnd
            else total - steps * PIXELS_PER_STEP
        )
        return steps
