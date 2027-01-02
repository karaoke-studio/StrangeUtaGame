"""The integrated Windows caption used by the character editor dialogs."""

from __future__ import annotations

import sys

from PyQt6.QtCore import QRect, QRectF, Qt
from PyQt6.QtGui import QColor, QFont, QPainter, QPen, QRadialGradient
from PyQt6.QtWidgets import (
    QAbstractButton,
    QApplication,
    QDialog,
    QHBoxLayout,
    QLabel,
    QWidget,
)
from qfluentwidgets import themeColor

from strange_uta_game.frontend.font_utils import ui_font
from strange_uta_game.frontend.theme import theme

if sys.platform == "win32":
    import ctypes
    from ctypes.wintypes import HWND, LPARAM, MSG, POINT, RECT, WPARAM


def use_editor_caption() -> bool:
    """Keep platform window controls on macOS, Linux and in high contrast."""
    if sys.platform != "win32" or QApplication.platformName() != "windows":
        return False
    accessibility = QApplication.styleHints().accessibility()
    return accessibility.contrastPreference() != Qt.ContrastPreference.HighContrast


class _CloseButton(QAbstractButton):
    def __init__(self, parent: QWidget, label: str):
        super().__init__(parent)
        self.setFixedSize(46, 40)
        self.setAccessibleName(label)
        self.setToolTip(label)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)

    def paintEvent(self, event):  # noqa: N802
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            ink = QColor("#eaebf0" if theme.is_dark else "#21242c")
            if self.underMouse() or self.isDown():
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QColor("#aa2331" if self.isDown() else "#c42b3b"))
                painter.drawRoundedRect(QRectF(3, 5, 40, 30), 8, 8)
                ink = QColor("white")
            painter.setPen(QPen(ink, 1.25, cap=Qt.PenCapStyle.RoundCap))
            painter.translate(self.width() / 2, self.height() / 2)
            painter.drawLine(-5, -5, 5, 5)
            painter.drawLine(-5, 5, 5, -5)


class EditorTitleBar(QWidget):
    """Draw the caption in the dialog, leaving the system frame and shadow intact."""

    _ICON = QRect(24, 10, 20, 20)

    def __init__(self, dialog: QDialog, close_label: str):
        super().__init__(dialog)
        self.setFixedHeight(40)
        layout = QHBoxLayout(self)
        layout.setSpacing(8)
        self.title = QLabel(dialog.windowTitle(), self)
        self.title.setTextFormat(Qt.TextFormat.PlainText)
        self.title.setObjectName("heading")
        self.title.setFont(ui_font(11, QFont.Weight.DemiBold))
        layout.addWidget(self.title)
        layout.addStretch()
        self.actions = QHBoxLayout()
        layout.addLayout(self.actions)
        self.close_button = _CloseButton(self, close_label)
        layout.addWidget(self.close_button)
        self.close_button.clicked.connect(dialog.close)
        dialog.windowTitleChanged.connect(self.title.setText)
        dialog.windowIconChanged.connect(self._sync_icon)
        theme.changed.connect(self.update)
        self._sync_icon()

    def _sync_icon(self):
        self._has_icon = not self.window().windowIcon().isNull()
        self._wave_x = self._ICON.x() + (32 if self._has_icon else 0)
        self.layout().setContentsMargins(self._wave_x + 26, 0, 3, 0)
        self.update()

    def paintEvent(self, event):  # noqa: N802
        with QPainter(self) as painter:
            painter.setRenderHints(
                QPainter.RenderHint.Antialiasing
                | QPainter.RenderHint.SmoothPixmapTransform
            )
            if not self.isActiveWindow():
                painter.setOpacity(0.72)
            accent = themeColor()
            tint = QColor(accent)
            tint.setAlpha(30 if theme.is_dark else 22)
            glow = QRadialGradient(18, -6, 46)
            glow.setColorAt(0, tint)
            tint.setAlpha(0)
            glow.setColorAt(1, tint)
            painter.save()
            painter.scale(6, 1)
            painter.fillRect(QRectF(0, 0, 64, self.height()), glow)
            painter.restore()
            if self._has_icon:
                self.window().windowIcon().paint(painter, self._ICON)
            painter.setPen(QPen(accent, 2, cap=Qt.PenCapStyle.RoundCap))
            for i, h in enumerate((1, 3, 6, 2, 1)):
                x = self._wave_x + i * 4
                painter.drawLine(x, 20 - h, x, 20 + h)

    def native_event(self, message):
        """Extend just the top edge. Windows still owns the three other borders."""
        msg = MSG.from_address(int(message))
        if msg.message not in (0x0083, 0x0084):
            return False, 0
        user32 = ctypes.windll.user32
        hwnd = HWND(msg.hWnd)
        if msg.message == 0x0083 and msg.wParam:  # WM_NCCALCSIZE
            rect = RECT.from_address(msg.lParam)
            top, left = rect.top, rect.left
            user32.DefWindowProcW(
                hwnd, msg.message, WPARAM(msg.wParam), LPARAM(msg.lParam)
            )
            rect.top = top + (rect.left - left if user32.IsZoomed(hwnd) else 0)
            return True, 0
        if msg.message != 0x0084:  # WM_NCHITTEST
            return False, 0
        # Native screen coordinates are signed and in device pixels.
        point = POINT(
            ctypes.c_short(msg.lParam).value, ctypes.c_short(msg.lParam >> 16).value
        )
        if not user32.ScreenToClient(hwnd, ctypes.byref(point)):
            return False, 0
        scale = self.devicePixelRatioF()
        x, y = point.x / scale, point.y / scale
        if not (0 <= x < self.width() and 0 <= y < self.height()):
            return False, 0
        dialog = self.window()
        if (
            y < 5
            and not dialog.isMaximized()
            and dialog.minimumHeight() < dialog.maximumHeight()
        ):
            if dialog.minimumWidth() < dialog.maximumWidth():
                if x < 6:
                    return True, 13  # HTTOPLEFT
                if x >= self.width() - 6:
                    return True, 14  # HTTOPRIGHT
            return True, 12  # HTTOP
        if x >= self.close_button.x() or self.actions.geometry().contains(
            int(x), int(y)
        ):
            return True, 1  # HTCLIENT: Qt buttons must receive the click.
        if self._has_icon and self._ICON.contains(int(x), int(y)):
            return True, 3  # HTSYSMENU
        return True, 2  # HTCAPTION: native move and window menu.
