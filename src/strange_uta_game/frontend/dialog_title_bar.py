"""Shared caption for application-owned dialogs and utility windows."""

from __future__ import annotations

import sys

from PyQt6.QtCore import QEvent, QRect, QRectF, Qt
from PyQt6.QtGui import QColor, QFont, QPainter, QPen, QRadialGradient
from PyQt6.QtWidgets import (
    QAbstractButton,
    QApplication,
    QDialog,
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QWidget,
)
from qfluentwidgets import themeColor

from strange_uta_game.frontend.font_utils import ui_font
from strange_uta_game.frontend.theme import theme
from strange_uta_game.frontend.window_sizing import available_rect

if sys.platform == "win32":
    import ctypes
    from ctypes.wintypes import HWND, LPARAM, MSG, POINT, RECT, WPARAM


def use_dialog_caption() -> bool:
    """Keep platform window controls on macOS, Linux and in high contrast."""
    if sys.platform != "win32" or QApplication.platformName() != "windows":
        return False
    accessibility = QApplication.styleHints().accessibility()
    return accessibility.contrastPreference() != Qt.ContrastPreference.HighContrast


class _CaptionButton(QAbstractButton):
    def __init__(self, parent: QWidget, action: str):
        super().__init__(parent)
        self.action = action
        self.native_hover = False
        self.setFixedSize(46, 40)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)

    def set_label(self, label: str):
        self.setAccessibleName(label)
        self.setToolTip(label)

    def paintEvent(self, event):  # noqa: N802
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            ink = QColor("#eaebf0" if theme.is_dark else "#21242c")
            if self.underMouse() or self.isDown() or self.native_hover:
                painter.setPen(Qt.PenStyle.NoPen)
                if self.action == "close":
                    painter.setBrush(QColor("#aa2331" if self.isDown() else "#c42b3b"))
                    ink = QColor("white")
                else:
                    tint = QColor(ink)
                    tint.setAlpha(40 if self.isDown() else 22)
                    painter.setBrush(tint)
                painter.drawRoundedRect(QRectF(3, 5, 40, 30), 8, 8)
            painter.setPen(QPen(ink, 1.25, cap=Qt.PenCapStyle.RoundCap))
            painter.translate(self.width() / 2, self.height() / 2)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            if self.action == "close":
                painter.drawLine(-5, -5, 5, 5)
                painter.drawLine(-5, 5, 5, -5)
            elif self.action == "minimize":
                painter.drawLine(-5, 0, 5, 0)
            elif self.window().isMaximized() or self.window().isFullScreen():
                painter.drawRoundedRect(QRectF(-5, -3, 8, 8), 1.5, 1.5)
                painter.drawLine(-3, -5, 5, -5)
                painter.drawLine(5, -5, 5, 3)
            else:
                painter.drawRoundedRect(QRectF(-5, -5, 10, 10), 1.5, 1.5)


class DialogTitleBar(QWidget):
    """Shared window controls, with either a dialog title or workspace content."""

    _ICON = QRect(24, 10, 20, 20)

    def __init__(self, dialog: QWidget, *, content: QWidget | None = None):
        super().__init__(dialog)
        self._custom_title = content is not None
        if self._custom_title:
            self._ICON = QRect(24, 9, 24, 24)
        self.setFixedHeight(42 if self._custom_title else 40)
        layout = QHBoxLayout(self)
        layout.setSpacing(0)
        if content is None:
            self.title = QLabel(self)
            self.title.setTextFormat(Qt.TextFormat.PlainText)
            self.title.setObjectName("heading")
            self.title.setFont(ui_font(11, QFont.Weight.DemiBold))
        else:
            self.title = content
        self.title.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )
        self.title.setMinimumWidth(40)
        layout.addWidget(self.title, 1)
        layout.addSpacing(8)
        self.actions = QHBoxLayout()
        layout.addLayout(self.actions)
        layout.addSpacing(8)
        self.minimize_button = self.maximize_button = None
        flags = dialog.windowFlags()
        if flags & Qt.WindowType.WindowMinimizeButtonHint:
            self.minimize_button = _CaptionButton(self, "minimize")
            layout.addWidget(self.minimize_button)
            self.minimize_button.clicked.connect(dialog.showMinimized)
        if flags & Qt.WindowType.WindowMaximizeButtonHint:
            self.maximize_button = _CaptionButton(self, "maximize")
            layout.addWidget(self.maximize_button)
            self.maximize_button.clicked.connect(self._toggle_maximized)
        self.close_button = _CaptionButton(self, "close")
        layout.addWidget(self.close_button)
        self.close_button.clicked.connect(dialog.close)
        dialog.windowTitleChanged.connect(self._sync_title)
        dialog.windowIconChanged.connect(self._sync_icon)
        self.title.installEventFilter(self)
        dialog.installEventFilter(self)
        theme.changed.connect(self._sync_theme)
        self._sync_theme()
        self._sync_icon()
        self._sync_title()
        self._sync_buttons()

    def _sync_theme(self):
        if not self._custom_title:
            ink = "#eaebf0" if theme.is_dark else "#21242c"
            self.title.setStyleSheet(f"color: {ink};")
        self.update()

    def mousePressEvent(self, event):  # noqa: N802
        # Fluent messages already own a frameless window. Let Qt handle
        # their drag gesture without replacing the host's nativeEvent.
        window = self.window()
        if (
            event.button() == Qt.MouseButton.LeftButton
            and window.windowFlags() & Qt.WindowType.FramelessWindowHint
            and window.windowHandle() is not None
            and window.windowHandle().startSystemMove()
        ):
            event.accept()
            return
        super().mousePressEvent(event)

    def _sync_title(self):
        text = self.window().windowTitle()
        self.title.setAccessibleName(text)
        if self._custom_title:
            self.title.update()
            return
        elided = self.title.fontMetrics().elidedText(
            text, Qt.TextElideMode.ElideRight, self.title.width()
        )
        self.title.setText(elided)
        self.title.setToolTip(Qt.convertFromPlainText(text) if text != elided else "")

    def preferred_width(self):
        """Show translated captions in full without expanding to a whole lyric."""
        text = self.title.fontMetrics().horizontalAdvance(self.window().windowTitle())
        controls = self.minimumSizeHint().width() - self.title.minimumWidth()
        return controls + min(340, text + 4)

    def _sync_buttons(self):
        self.close_button.set_label(self.tr("关闭"))
        if self.minimize_button is not None:
            self.minimize_button.set_label(self.tr("最小化"))
        if self.maximize_button is not None:
            expanded = self.window().isMaximized() or self.window().isFullScreen()
            self.maximize_button.set_label(
                self.tr("还原窗口") if expanded else self.tr("最大化")
            )
            self.maximize_button.update()

    def _toggle_maximized(self):
        window = self.window()
        if window.isMaximized() or window.isFullScreen():
            window.showNormal()
        else:
            window.showMaximized()

    def eventFilter(self, watched, event):  # noqa: N802
        if watched is self.title and event.type() in (
            QEvent.Type.Resize,
            QEvent.Type.FontChange,
        ):
            self._sync_title()
        elif event.type() in (
            QEvent.Type.WindowStateChange,
            QEvent.Type.LanguageChange,
        ):
            self._sync_buttons()
        return False

    def _sync_icon(self):
        self._has_icon = not self.window().windowIcon().isNull()
        left = self._ICON.x()
        if self._has_icon:
            left += self._ICON.width() + (10 if self._custom_title else 12)
        self._wave_x = left
        self.layout().setContentsMargins(left if self._custom_title else left + 26, 0, 3, 0)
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
            if self._custom_title:
                return
            painter.setPen(QPen(accent, 2, cap=Qt.PenCapStyle.RoundCap))
            for i, h in enumerate((1, 3, 6, 2, 1)):
                x = self._wave_x + i * 4
                painter.drawLine(x, 20 - h, x, 20 + h)

    def _maximize_event(self, msg):
        """HTMAXBUTTON also exposes the Windows 11 Snap Layouts menu."""
        button = self.maximize_button
        if msg.message in (0x00A0, 0x02A2):  # WM_NCMOUSEMOVE, WM_NCMOUSELEAVE
            hovering = msg.message == 0x00A0 and msg.wParam == 9
            if hovering != button.native_hover:
                button.native_hover = hovering
                button.update()
        elif msg.message == 0x00A1 and msg.wParam == 9:  # WM_NCLBUTTONDOWN
            button.setDown(True)
            ctypes.windll.user32.SetCapture(HWND(msg.hWnd))
            return True, 0
        elif msg.message == 0x0202 and button.isDown():  # WM_LBUTTONUP
            button.setDown(False)
            ctypes.windll.user32.ReleaseCapture()
            scale = self.devicePixelRatioF()
            x = ctypes.c_short(msg.lParam).value / scale
            y = ctypes.c_short(msg.lParam >> 16).value / scale
            if QRectF(button.geometry()).contains(x, y):
                button.click()
            return True, 0
        elif msg.message == 0x0215:  # WM_CAPTURECHANGED
            button.setDown(False)
        return False, 0

    def native_event(self, message, *, handle_frame: bool = True):
        """Extend just the top edge. Windows still owns the three other borders."""
        msg = MSG.from_address(int(message))
        if msg.message not in (0x0083, 0x0084):
            if self.maximize_button is not None:
                return self._maximize_event(msg)
            return False, 0
        user32 = ctypes.windll.user32
        hwnd = HWND(msg.hWnd)
        if handle_frame and msg.message == 0x0083 and msg.wParam:  # WM_NCCALCSIZE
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
            and not dialog.isFullScreen()
            and dialog.minimumHeight() < dialog.maximumHeight()
        ):
            if dialog.minimumWidth() < dialog.maximumWidth():
                if x < 6:
                    return True, 13  # HTTOPLEFT
                if x >= self.width() - 6:
                    return True, 14  # HTTOPRIGHT
            return True, 12  # HTTOP
        if (
            self.maximize_button is not None
            and self.maximize_button.geometry().contains(int(x), int(y))
        ):
            return True, 9  # HTMAXBUTTON
        if (
            (self.minimize_button is not None and x >= self.minimize_button.x())
            or x >= self.close_button.x()
            or self.actions.geometry().contains(int(x), int(y))
        ):
            return True, 1  # HTCLIENT: Qt buttons must receive the click.
        if self._has_icon and self._ICON.contains(int(x), int(y)):
            return True, 3  # HTSYSMENU
        return True, 2  # HTCAPTION: native move and window menu.


class WindowCaptionMixin:
    """Opt in per application window, without touching Qt's own dialogs."""

    _title_bar: DialogTitleBar | None = None

    def _install_title_bar(self):
        layout = self.layout()
        if (
            self._title_bar is not None
            or layout is None
            or layout.menuBar() is not None
            or not self.isWindow()
            or self.windowFlags() & Qt.WindowType.FramelessWindowHint
            or not use_dialog_caption()
        ):
            return

        # A content-sized dialog grows with its layout. For hand-sized dialogs,
        # reserve the same space explicitly, once, up to the available screen.
        state = self.windowState()
        layout.activate()
        sized = self.testAttribute(Qt.WidgetAttribute.WA_Resized)
        size = self.size()
        minimum, maximum = self.minimumHeight(), self.maximumHeight()
        explicit_minimum = minimum != layout.totalMinimumSize().height()
        self._title_bar = DialogTitleBar(self)
        layout.setMenuBar(self._title_bar)
        if sys.platform == "win32" and self.windowHandle() is not None:
            # A preselected window state can create an HWND before the layout
            # exists. Recalculate the native frame before restoring the size.
            # FRAMECHANGED | NOSIZE | NOMOVE | NOZORDER | NOACTIVATE
            hwnd = HWND(int(self.windowHandle().winId()))
            ctypes.windll.user32.SetWindowPos(hwnd, None, 0, 0, 0, 0, 0x0037)
        extra = self._title_bar.height()
        limit = available_rect(self).height() - 16
        if minimum == maximum:
            self.setFixedHeight(minimum + extra)
        elif explicit_minimum:
            self.setMinimumHeight(min(minimum + extra, max(minimum, limit), maximum))
        if sized and state == Qt.WindowState.WindowNoState:
            self.resize(
                size.width(), min(size.height() + extra, max(size.height(), limit))
            )
        if state != self.windowState():
            self.setWindowState(state)

    def setVisible(self, visible: bool):  # noqa: N802
        if visible:
            self._install_title_bar()
            if self._title_bar is not None and self.windowHandle() is None:
                if not self.testAttribute(Qt.WidgetAttribute.WA_Resized):
                    self.adjustSize()
                # Resolve Qt's initial system-caption estimate before showing.
                requested = self.size()
                requested.setWidth(
                    max(requested.width(), self._title_bar.preferred_width())
                )
                self.winId()
                self.resize(requested)
        super().setVisible(visible)

    def nativeEvent(self, event_type, message):  # noqa: N802
        if sys.platform == "win32" and self._title_bar is not None:
            return self._title_bar.native_event(message)
        return False, 0


class AppDialog(WindowCaptionMixin, QDialog):
    """A regular QDialog with the shared desktop caption."""
