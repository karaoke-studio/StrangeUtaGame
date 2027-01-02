"""Title, navigation and outer surfaces of the standalone lyrics workspace."""

from __future__ import annotations

from PyQt6.QtCore import QRect, QRectF, Qt
from PyQt6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPen
from PyQt6.QtWidgets import QWidget
from qfluentwidgets import (
    FluentIconBase,
    NavigationBar,
    NavigationBarPushButton,
    NavigationItemPosition,
)

from strange_uta_game.frontend.font_utils import ui_font
from strange_uta_game.frontend.theme import ThemeColors, theme

# Fluent expects both variants at registration time.
_LIGHT = ThemeColors(is_dark=False)
_DARK = ThemeColors(is_dark=True)

WORKSPACE_STYLE = f"""
    MSFluentWindow {{ background-color: {_LIGHT.workspace_bg.name()}; }}
    MSFluentWindow[sugDark="true"] {{ background-color: {_DARK.workspace_bg.name()}; }}
    MSFluentWindow > StackedWidget {{
        border: 1px solid {_LIGHT.workspace_border.name()};
        border-radius: 10px;
        background-color: {_LIGHT.workspace_card.name()};
    }}
    MSFluentWindow[sugDark="true"] > StackedWidget {{
        background-color: {_DARK.workspace_card.name()};
        border-color: {_DARK.workspace_border.name()};
    }}
    MSFluentWindow > StackedWidget[isTransparent=true] {{
        background-color: transparent;
        border: none;
    }}
"""


EMBEDDED_STYLE = f"""
    MSFluentWindow {{ background-color: {_LIGHT.embedded_bg.name()}; }}
    MSFluentWindow[sugDark="true"] {{ background-color: {_DARK.embedded_bg.name()}; }}
    MSFluentWindow > StackedWidget {{
        border: 1px solid {_LIGHT.embedded_border.name(QColor.NameFormat.HexArgb)};
        border-right: none;
        border-bottom: none;
        border-top-left-radius: 10px;
        background-color: {_LIGHT.embedded_panel.name(QColor.NameFormat.HexArgb)};
    }}
    MSFluentWindow[sugDark="true"] > StackedWidget {{
        border-color: {_DARK.embedded_border.name(QColor.NameFormat.HexArgb)};
        background-color: {_DARK.embedded_panel.name(QColor.NameFormat.HexArgb)};
    }}
    MSFluentWindow > StackedWidget[isTransparent=true] {{
        background-color: transparent;
        border: none;
    }}
"""


class WorkspaceCaption(QWidget):
    """Present the project separately from the full OS title used for task switching."""

    _APP = "StrangeUtaGame"
    _CREDIT = "Bilibili @不会说话的呆轩cc"

    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self._brand_font = ui_font(11, QFont.Weight.DemiBold)
        self._context_font = ui_font(10, QFont.Weight.Medium)
        self._detail_font = ui_font(9)
        self._context = ""
        self._unsaved = ""
        self.display_name = ""
        self._wave_x = QFontMetrics(self._brand_font).horizontalAdvance(self._APP) + 13
        self._start_x = self._wave_x + 30
        self._credit_width = QFontMetrics(self._detail_font).horizontalAdvance(
            self._CREDIT
        )
        self._badge_width = 0
        self._show_credit = True
        self._badge_x = 0
        self.setMinimumWidth(220)
        theme.changed.connect(self.update)

    def set_context(self, name: str, unsaved: str = ""):
        if (name, unsaved) == (self._context, self._unsaved):
            return
        self._context, self._unsaved = name, unsaved
        self._badge_width = (
            QFontMetrics(self._detail_font).horizontalAdvance(unsaved) + 25
            if unsaved
            else 0
        )
        self._fit_text()

    def resizeEvent(self, event):  # noqa: N802
        super().resizeEvent(event)
        self._fit_text()

    def _fit_text(self):
        width = self.width() - self._start_x - self._badge_width - 12
        self._show_credit = width >= self._credit_width + 260
        if self._show_credit:
            width -= self._credit_width + 36
        metrics = QFontMetrics(self._context_font)
        self.display_name = metrics.elidedText(
            self._context, Qt.TextElideMode.ElideMiddle, max(0, width)
        )
        self._badge_x = (
            self._start_x + metrics.horizontalAdvance(self.display_name) + 10
        )
        self.setToolTip(
            Qt.convertFromPlainText(self._context)
            if self.display_name != self._context
            else ""
        )
        self.update()

    def paintEvent(self, event):  # noqa: N802
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            if not self.isActiveWindow():
                painter.setOpacity(0.78)
            middle = self.height() // 2
            left = Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft
            painter.setFont(self._brand_font)
            painter.setPen(theme.workspace_text)
            painter.drawText(self.rect(), left, self._APP)
            accent = theme.ui_accent
            painter.setPen(QPen(accent, 2.2, cap=Qt.PenCapStyle.RoundCap))
            for i, amplitude in enumerate((1, 4, 7, 3, 1)):
                x = self._wave_x + 4 * i
                painter.drawLine(x, middle - amplitude, x, middle + amplitude)
            painter.setPen(theme.workspace_secondary)
            painter.setFont(self._context_font)
            painter.drawText(
                self.rect().adjusted(self._start_x, 0, 0, 0), left, self.display_name
            )
            painter.setFont(self._detail_font)
            if self._unsaved:
                rect = QRect(self._badge_x, middle - 11, self._badge_width, 22)
                tint = theme.workspace_selection
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(tint)
                painter.drawRoundedRect(rect, 11, 11)
                painter.setBrush(accent)
                painter.drawEllipse(self._badge_x + 8, middle - 3, 6, 6)
                painter.setPen(theme.workspace_text)
                painter.drawText(rect.adjusted(18, 0, 0, 0), left, self._unsaved)
            if self._show_credit:
                painter.setPen(theme.workspace_secondary)
                painter.drawText(
                    self.rect().adjusted(0, 0, -14, 0),
                    Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight,
                    self._CREDIT,
                )


class _WorkspaceItem(NavigationBarPushButton):
    """Keep Fluent navigation behavior and its moving selection indicator."""

    def __init__(self, icon, text, selectable, selected_icon, parent):
        super().__init__(icon, text, selectable, selected_icon, parent)
        self.setFixedSize(64, 62)
        self.setFont(ui_font(9))
        self.setAccessibleName(text)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def setText(self, text):  # noqa: N802
        super().setText(text)
        self.setAccessibleName(text)

    def indicatorRect(self):  # noqa: N802
        return QRectF(0, 19, 3, 24)

    def paintEvent(self, event):  # noqa: N802
        with QPainter(self) as painter:
            painter.setRenderHints(
                QPainter.RenderHint.Antialiasing
                | QPainter.RenderHint.SmoothPixmapTransform
            )
            active = self.isSelected or self.isAboutSelected
            accent = theme.ui_accent
            painter.setPen(Qt.PenStyle.NoPen)
            if active or self.isPressed or self.isEnter:
                fill = theme.workspace_selection if active else theme.workspace_hover
                if self.isPressed:
                    fill.setAlpha(fill.alpha() + 12)
                painter.setBrush(fill)
                painter.drawRoundedRect(self.rect(), 10, 10)
            if self.isSelected and not self.isAboutSelected:
                painter.setBrush(accent)
                painter.drawRoundedRect(self.indicatorRect(), 1.5, 1.5)
            if not self.isEnabled():
                painter.setOpacity(0.45)
            color = (
                theme.workspace_text
                if active or self.isEnter
                else theme.workspace_secondary
            )
            icon = (self._selectedIcon or self._icon) if active else self._icon
            if isinstance(icon, FluentIconBase):
                icon.render(
                    painter,
                    QRectF(22, 10, 20, 20),
                    fill=(accent if active else color).name(),
                )
            else:
                self._drawIcon(painter)
            font = self.font()
            if active:
                font.setWeight(QFont.Weight.DemiBold)
            painter.setFont(font)
            painter.setPen(color)
            painter.drawText(
                QRect(0, 32, self.width(), 22),
                Qt.AlignmentFlag.AlignCenter,
                self.text(),
            )


class WorkspaceNavigation(NavigationBar):
    """The four existing routes, in their original order and positions."""

    def __init__(self, parent):
        super().__init__(parent)
        self.setFixedWidth(80)
        self.vBoxLayout.setContentsMargins(0, 0, 0, 0)
        for layout in (self.topLayout, self.bottomLayout, self.scrollLayout):
            layout.setContentsMargins(8, 0, 8, 0)
            layout.setSpacing(6)

    def addItem(  # noqa: N802
        self,
        routeKey,  # noqa: N803
        icon,
        text,
        onClick=None,  # noqa: N803
        selectable=True,
        selectedIcon=None,  # noqa: N803
        position=NavigationItemPosition.TOP,
    ):
        if routeKey in self.items:
            return self.widget(routeKey)
        item = _WorkspaceItem(icon, text, selectable, selectedIcon, self)
        self.addWidget(routeKey, item, onClick, position)
        return item
