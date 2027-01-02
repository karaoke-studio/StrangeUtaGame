"""Shared singer rows. Selection tint is independent of project colors."""

from __future__ import annotations

from PyQt6.QtCore import QRect, QRectF, QSize, Qt
from PyQt6.QtGui import QColor, QFont, QIcon, QPainter, QPainterPath, QPen, QPixmap
from PyQt6.QtWidgets import QAbstractItemView, QFrame, QStyle, QStyledItemDelegate
from qfluentwidgets import SmoothScrollDelegate

from strange_uta_game.frontend.font_utils import ui_font
from strange_uta_game.frontend.theme import theme

# UserRole and UserRole + 1 belong to the existing selection and filter APIs.
_ROW = Qt.ItemDataRole.UserRole + 2
_LEFT = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter


def set_singer_row(item, singer, name: str | None = None):
    """Keep item.text() available to keyboard search and screen readers."""
    colors = singer.get_all_colors()
    item.setData(
        _ROW,
        (name or singer.name, singer.group, singer.is_default, singer.enabled, colors),
    )
    item.setToolTip(Qt.convertFromPlainText(item.text() + "\n" + " / ".join(colors)))


def paint_colors(painter: QPainter, rect: QRect, colors, radius=6):
    """Use the same top-to-bottom color order as the timing editor."""
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    shape = QPainterPath()
    shape.addRoundedRect(QRectF(rect).adjusted(0.5, 0.5, -0.5, -0.5), radius, radius)
    painter.setClipPath(shape, Qt.ClipOperation.IntersectClip)
    count = len(colors)
    if not count:
        painter.fillRect(rect, theme.bg_secondary)
    for i, color in enumerate(colors):
        y = rect.y() + rect.height() * i // count
        end = rect.y() + rect.height() * (i + 1) // count
        painter.fillRect(rect.x(), y, rect.width(), end - y, QColor(color))
    painter.restore()
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    outline = theme.workspace_secondary if colors else theme.workspace_border
    if colors:
        outline.setAlpha(70)
    painter.setPen(QPen(outline))
    painter.drawPath(shape)
    painter.restore()


def singer_icon(colors: list[str], w: int = 32, h: int = 18) -> QIcon:
    """生成演唱者分色预览图标（用于列表 item icon）"""
    pixmap = QPixmap(w, h)
    pixmap.fill(Qt.GlobalColor.transparent)
    with QPainter(pixmap) as painter:
        paint_colors(painter, pixmap.rect(), colors, 4)
    return QIcon(pixmap)


class SingerRowDelegate(QStyledItemDelegate):
    """Paint only the rows in view, including during drag-and-drop."""

    def __init__(self, view: QAbstractItemView, *, numbered: bool = False):
        super().__init__(view)
        self._numbered = numbered
        self._name_font = ui_font(11, QFont.Weight.DemiBold)
        self._detail_font = ui_font(10)
        self._small_font = ui_font(9)
        self._default = self.tr("默认")
        self._disabled = self.tr("已禁用")
        view.setItemDelegate(self)
        view.setMouseTracking(True)
        view.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll = SmoothScrollDelegate(view)
        view.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        view.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        view.setStyleSheet(
            "QAbstractItemView { background: transparent; border: none; outline: none; }"
        )
        theme.changed.connect(view.viewport().update)

    def sizeHint(self, option, index):  # noqa: N802
        return QSize(180, 50 if self._numbered else 46)

    def paint(self, painter, option, index):
        data = index.data(_ROW)
        if not data:
            return super().paint(painter, option, index)
        name, group, default, enabled, colors = data
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        hovered = bool(option.state & QStyle.StateFlag.State_MouseOver)
        focus = bool(option.state & QStyle.StateFlag.State_HasFocus)
        rect = option.rect.adjusted(0, 2, -2, -2)
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setClipRect(option.rect, Qt.ClipOperation.IntersectClip)
        cy = rect.center().y()
        accent = theme.ui_accent
        tint = theme.workspace_selection if selected else theme.workspace_hover
        if selected or hovered or focus:
            painter.setBrush(tint)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawRoundedRect(rect, 8, 8)
        if selected:
            painter.setBrush(accent)
            painter.drawRoundedRect(rect.left(), cy - 11, 3, 22, 1.5, 1.5)
        left = rect.left() + 12
        right = rect.right() - 12
        if self._numbered:
            painter.setFont(self._small_font)
            painter.setPen(theme.workspace_secondary)
            painter.drawText(
                QRect(left, rect.top(), 32, rect.height()),
                Qt.AlignmentFlag.AlignCenter,
                f"{index.row() + 1:02d}",
            )
            left += 42
        paint_colors(painter, QRect(left, cy - 13, 40, 26), colors)
        left += 52
        painter.setFont(self._small_font)
        for text in (
            self._disabled if not enabled else "",
            self._default if default else "",
        ):
            if not text:
                continue
            width = painter.fontMetrics().horizontalAdvance(text) + 18
            if right - left < width + 52:
                break
            badge = QRect(right - width, cy - 11, width, 22)
            fill = (
                theme.workspace_selection
                if text == self._default
                else theme.workspace_hover
            )
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(fill)
            painter.drawRoundedRect(badge, 8, 8)
            painter.setPen(
                theme.workspace_text
                if text == self._default
                else theme.workspace_secondary
            )
            painter.drawText(badge, Qt.AlignmentFlag.AlignCenter, text)
            right -= width + 12
        if group and right - left > 110:
            painter.setPen(theme.workspace_secondary)
            painter.setFont(self._detail_font)
            group = painter.fontMetrics().elidedText(
                group, Qt.TextElideMode.ElideRight, (right - left) // 3
            )
            width = painter.fontMetrics().horizontalAdvance(group)
            painter.drawText(
                QRect(right - width, rect.top(), width, rect.height()), _LEFT, group
            )
            right -= width + 18
        painter.setPen(theme.workspace_text if enabled else theme.workspace_secondary)
        painter.setFont(self._name_font)
        available = max(0, right - left)
        name = painter.fontMetrics().elidedText(
            name, Qt.TextElideMode.ElideRight, available
        )
        painter.drawText(QRect(left, rect.top(), available, rect.height()), _LEFT, name)
        painter.restore()
