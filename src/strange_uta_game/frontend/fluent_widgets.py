"""Fluent 风格的通用控件 / 对话框封装。

集中存放用于替换原生 Qt 控件的 qfluentwidgets 封装，使其在深色模式下
（尤其 Win10）也能被 qfluentwidgets 主题正确接管，不再退化为系统原生外观。

- ``FluentGroupBox``：替代原生 ``QGroupBox``（qfluentwidgets 无 GroupBox，
  这里用受主题管理的 ``SimpleCardWidget`` + 标题实现）。
- ``RangeSlider``：双柄范围滑块（qfluentwidgets 社区版无此控件，自绘）。
- ``ThemedMenuLineEdit`` / ``ThemedMenuTextEdit``：原生 ``QLineEdit`` /
  ``QTextEdit`` 换用 qfluentwidgets 主题右键菜单（原生菜单不跟主题，
  深色模式下仍是系统白色弹窗）。
- ``message_info`` / ``message_warning`` / ``message_error`` / ``message_question``：
  替代 ``QMessageBox`` 的常见用法，与编辑工作区使用相同的卡片和操作栏。
"""

from __future__ import annotations

import math
from functools import partial
from typing import Callable, Optional, Sequence

from PyQt6.QtCore import (
    QAbstractAnimation,
    QCoreApplication,
    QEasingCurve,
    QEvent,
    QPointF,
    QRectF,
    QSize,
    Qt,
    QTimer,
    QVariantAnimation,
    pyqtSignal,
)
from PyQt6.QtGui import QColor, QFont, QIcon, QLinearGradient, QPainter, QPainterPath, QPen
from PyQt6.QtWidgets import (
    QAbstractButton,
    QApplication,
    QBoxLayout,
    QButtonGroup,
    QDialog,
    QHBoxLayout,
    QLayout,
    QLineEdit,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    FluentIcon,
    IndeterminateProgressRing,
    LineEditMenu,
    SimpleCardWidget,
    StrongBodyLabel,
    FluentIconBase,
    isDarkTheme,
    themeColor,
)
# TextEditMenu 未在包顶层导出，按库内部用法从子模块导入。
from qfluentwidgets.components.widgets.menu import TextEditMenu

from strange_uta_game.frontend.appearance import relative_luminance
from strange_uta_game.frontend.font_utils import ui_font
from strange_uta_game.frontend.window_sizing import clamp_size
from strange_uta_game.frontend.workbench import ActionDialog, style_action_button
from strange_uta_game.frontend.theme import theme
from strange_uta_game.frontend.ui_motion import (
    ActionButton as PushButton,
    FeedbackMotion,
    HoverMotion,
    PrimaryActionButton as PrimaryPushButton,
    can_animate,
)


class ThemedMenuLineEdit(QLineEdit):
    """原生 ``QLineEdit``，右键菜单换成 qfluentwidgets 主题菜单。

    适用于必须保持原生外观/布局、只缺主题化右键菜单的输入框
    （qfluentwidgets 自带的 ``LineEdit`` 可直接用时优先用后者）。
    """

    def contextMenuEvent(self, event):
        LineEditMenu(self).exec(event.globalPos())


class ThemedMenuTextEdit(QTextEdit):
    """原生 ``QTextEdit``，右键菜单换成 qfluentwidgets 主题菜单。

    只读预览同样适用（``TextEditMenu`` 会按 ``isReadOnly`` 收窄菜单项）。
    ``QPlainTextEdit`` 场景请直接在子类里用 ``TextEditMenu`` 重写
    ``contextMenuEvent``（见 fulltext_interface.LineNumberPlainTextEdit）。
    """

    def contextMenuEvent(self, event):
        TextEditMenu(self).exec(event.globalPos())


class _WorkspaceSwitchItem(HoverMotion, QAbstractButton):
    """药丸分段切换器中的单个自绘文字项。"""

    def __init__(
        self,
        text: str,
        icon: Optional[FluentIconBase],
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._text = text
        self._icon = icon
        self._icons: dict[bool, tuple[QColor, QIcon]] = {}
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)

    def setText(self, text: str) -> None:
        self._text = text
        self.updateGeometry()
        self.update()

    def text(self) -> str:
        return self._text

    def sizeHint(self) -> QSize:
        width = 36 + self.fontMetrics().horizontalAdvance(self._text)
        if self._icon is not None:
            width += 21
        return QSize(max(96, width), 26)

    def paintEvent(self, _event) -> None:
        owner = self.parentWidget()
        moving = owner._animation.state() == QAbstractAnimation.State.Running
        if not self.isEnabled():
            normal = theme.text_disabled
        elif self.underMouse():
            normal = theme.text_primary
        elif theme.is_dark:
            normal = theme.text_secondary.lighter(113)
        else:
            normal = theme.text_secondary.darker(126)
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            if not moving:
                if not self.isChecked() and self.hover_progress():
                    alpha = round((24 if theme.is_dark else 160) * self.hover_progress())
                    painter.setPen(Qt.PenStyle.NoPen)
                    painter.setBrush(QColor(255, 255, 255, alpha))
                    radius = self.height() / 2
                    painter.drawRoundedRect(QRectF(self.rect()), radius, radius)
                foreground = owner.thumb_text_color() if self.isChecked() else normal
                self._draw_content(painter, foreground, self.isChecked())
                return

            # 选中状态已同步切换，字色却要跟着药丸边界走，包括滑过的中间项。
            thumb = owner._current_thumb_rect().translated(-self.x(), -self.y())
            bounds = QRectF(self.rect())
            if not thumb.intersects(bounds):
                self._draw_content(painter, normal, False)
                return
            selected = QPainterPath()
            selected.addRoundedRect(thumb, thumb.height() / 2, thumb.height() / 2)
            area = QPainterPath()
            area.addRect(bounds)
            painter.setClipPath(area.subtracted(selected))
            self._draw_content(painter, normal, False)
            painter.setClipPath(selected)
            self._draw_content(painter, owner.thumb_text_color(), True)

    def _draw_content(self, painter: QPainter, foreground: QColor, highlighted: bool) -> None:
        font = QFont(self.font())
        if self.isChecked():
            font.setWeight(QFont.Weight.DemiBold)
        painter.setFont(font)
        text_width = painter.fontMetrics().horizontalAdvance(self._text)
        content_width = text_width + (21 if self._icon is not None else 0)
        x = (self.width() - content_width) / 2
        if self._icon is not None:
            rect = QRectF(x, (self.height() - 15) / 2, 15, 15).toRect()
            # 每项最多缓存两种前景，逐帧裁切时不重复解析和着色 SVG。
            cached = self._icons.get(highlighted)
            if cached is None or cached[0] != foreground:
                cached = self._icons[highlighted] = (foreground, self._icon.icon(color=foreground))
            cached[1].paint(
                painter, rect, Qt.AlignmentFlag.AlignCenter,
                QIcon.Mode.Normal, QIcon.State.On,
            )
            x += 21

        painter.setPen(foreground)
        painter.drawText(
            QRectF(x, 0, text_width + 2, self.height()),
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            self._text,
        )


class WorkspaceSwitcher(QWidget):
    """与工作台同款的浅灰轨道 + 主色药丸分段切换器。"""

    currentItemChanged = pyqtSignal(str)

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setFixedHeight(32)
        self.setAccessibleName(self.tr("工作区切换"))
        self._items: dict[str, _WorkspaceSwitchItem] = {}
        self._current_key: Optional[str] = None
        self._group = QButtonGroup(self)
        self._group.setExclusive(True)
        self._animation = QVariantAnimation(self)
        self._animation.setDuration(180)
        self._animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._animation.valueChanged.connect(self._repaint_items)
        # 所有颜色均从 SUG ThemeManager 实时读取；主题切换后主动重绘，
        # 保证深色/浅色模式无需再次悬停或切换选项就立即更新。
        theme.changed.connect(self._on_theme_changed)
        try:
            from qfluentwidgets.common.config import qconfig

            qconfig.themeColorChanged.connect(self._on_theme_changed)
        except Exception:
            pass
        layout = QHBoxLayout(self)
        layout.setContentsMargins(3, 3, 3, 3)
        layout.setSpacing(2)

    def addItem(
        self,
        routeKey: str,
        text: str,
        onClick: Optional[Callable[[bool], None]] = None,
        icon: Optional[FluentIconBase] = None,
    ) -> _WorkspaceSwitchItem:
        if routeKey in self._items:
            return self._items[routeKey]
        item = _WorkspaceSwitchItem(text, icon, self)
        if onClick is not None:
            item.clicked.connect(onClick)
        item.clicked.connect(lambda _checked=False, key=routeKey: self.setCurrentItem(key))
        self.layout().addWidget(item)
        self._group.addButton(item)
        self._items[routeKey] = item
        if self._current_key is None:
            self._apply_current(routeKey, animate=False)
        return item

    def setItemText(self, routeKey: str, text: str) -> None:
        if routeKey in self._items:
            self._items[routeKey].setText(text)

    def setCurrentItem(self, routeKey: Optional[str]) -> None:
        if routeKey is None or routeKey not in self._items or routeKey == self._current_key:
            return
        self._apply_current(routeKey, animate=can_animate(self))

    def currentRouteKey(self) -> Optional[str]:
        return self._current_key

    def _apply_current(self, routeKey: str, *, animate: bool) -> None:
        start = self._current_thumb_rect()
        self._animation.stop()
        self._current_key = routeKey
        self._items[routeKey].setChecked(True)
        target = QRectF(self._items[routeKey].geometry())
        if animate and start.isValid() and start != target:
            self._animation.setStartValue(start)
            self._animation.setEndValue(target)
            self._animation.start()
        self._repaint_items()
        self.currentItemChanged.emit(routeKey)

    def _current_thumb_rect(self) -> QRectF:
        if self._animation.state() == QAbstractAnimation.State.Running:
            return self._animation.currentValue()
        if self._current_key is None:
            return QRectF()
        return QRectF(self._items[self._current_key].geometry())

    def thumb_text_color(self) -> QColor:
        if not self.isEnabled():
            return theme.text_secondary
        # Fluent 会在深色模式下提亮强调色，且独立版允许任意自选色。
        return QColor("#000000" if relative_luminance(themeColor()) > 0.18 else "#FFFFFF")

    def _repaint_items(self) -> None:
        for item in self._items.values():
            item.update()
        self.update()

    def _on_theme_changed(self) -> None:
        self._animation.stop()
        self._repaint_items()

    def hideEvent(self, event) -> None:  # noqa: N802
        self._animation.stop()
        super().hideEvent(event)

    def resizeEvent(self, event) -> None:
        self._animation.stop()
        super().resizeEvent(event)

    def changeEvent(self, event) -> None:  # noqa: N802
        if event.type() in (QEvent.Type.EnabledChange, QEvent.Type.LanguageChange):
            self._animation.stop()
        super().changeEvent(event)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        track = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        recess = QLinearGradient(track.topLeft(), track.bottomLeft())
        recess.setColorAt(0, theme.bg_secondary.darker(109 if theme.is_dark else 103))
        recess.setColorAt(0.5, theme.bg_secondary)
        painter.setPen(theme.border_primary)
        painter.setBrush(recess)
        painter.drawRoundedRect(track, self.height() / 2, self.height() / 2)
        thumb = self._current_thumb_rect()
        if thumb.isValid() and thumb.width() > 0:
            radius = thumb.height() / 2
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(0, 0, 0, 26))
            painter.drawRoundedRect(thumb.adjusted(0, 1, 0, 1.5), radius, radius)
            # 这里跟随 themeColor()，不能误用时间轴专用的青色 accent_primary。
            accent = themeColor() if self.isEnabled() else theme.border_primary
            highlight = QLinearGradient(thumb.topLeft(), thumb.bottomLeft())
            highlight.setColorAt(0, accent.lighter(115))
            highlight.setColorAt(0.32, accent)
            painter.setBrush(highlight)
            painter.drawRoundedRect(thumb, radius, radius)


class _MessageIcon(QWidget):
    """A small cue beside the message, independent of its title or language."""

    def __init__(self, icon: FluentIcon, parent):
        super().__init__(parent)
        self._icon = icon
        self.setFixedSize(36, 36)
        theme.changed.connect(self.update)

    def paintEvent(self, event):
        color = theme.ui_accent
        if self._icon == FluentIcon.FLAG:
            color = theme.workspace_warning
        elif self._icon == FluentIcon.CANCEL:
            color = theme.status_error_text
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setPen(Qt.PenStyle.NoPen)
            tint = QColor(color)
            tint.setAlpha(theme.workspace_selection.alpha())
            painter.setBrush(tint)
            painter.drawEllipse(self.rect())
            self._icon.render(painter, QRectF(9, 9, 18, 18), fill=color.name())


class FluentMessageBox(ActionDialog):
    """独立消息窗口，沿用项目标题栏，嵌入宿主时也不覆盖宿主的操作区。"""

    def __init__(
        self,
        title: str,
        content: str,
        parent: Optional[QWidget] = None,
        *,
        buttons: Sequence[str] | None = None,
        default: int = 0,
        icon: FluentIcon | None = FluentIcon.INFO,
    ):
        if buttons is None:
            buttons = (
                QCoreApplication.translate("FluentDialogs", "确定"),
                QCoreApplication.translate("FluentDialogs", "取消"),
            )
        super().__init__(parent, title, buttons, default)
        self.content = content
        row = QHBoxLayout()
        row.setSpacing(12)
        if icon is None:
            self.symbol = IndeterminateProgressRing(self, start=False)
            self.symbol.setFixedSize(32, 32)
            self.symbol.setStrokeWidth(3)
            self.finished.connect(self.symbol.stop)
        else:
            self.symbol = _MessageIcon(icon, self)
        row.addWidget(self.symbol, 0, Qt.AlignmentFlag.AlignTop)

        # 保留原文的换行和命令。长路径可在行内折行，超长详情只滚动正文。
        self.contentLabel = ThemedMenuTextEdit(self)
        self.contentLabel.setObjectName("messageBody")
        self.contentLabel.setReadOnly(True)
        self.contentLabel.setTabChangesFocus(True)
        self.contentLabel.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        self.contentLabel.setFont(ui_font(11))
        self.contentLabel.document().setDocumentMargin(0)
        self.contentLabel.setPlainText(content)
        self.contentLabel.setAccessibleName(title)
        self.setContentCopyable(False)
        self.setAccessibleDescription(content)
        row.addWidget(self.contentLabel, 1, Qt.AlignmentFlag.AlignVCenter)
        self.viewLayout.addLayout(row)
        self.setWindowModality(Qt.WindowModality.NonModal)

    def setContentCopyable(self, copyable: bool):
        flags = Qt.TextInteractionFlag
        self.contentLabel.setTextInteractionFlags(
            flags.TextSelectableByMouse | flags.TextSelectableByKeyboard
            if copyable
            else flags.NoTextInteraction
        )
        self.contentLabel.setFocusPolicy(
            Qt.FocusPolicy.ClickFocus if copyable else Qt.FocusPolicy.NoFocus
        )
        self.contentLabel.setContextMenuPolicy(
            Qt.ContextMenuPolicy.DefaultContextMenu
            if copyable
            else Qt.ContextMenuPolicy.NoContextMenu
        )

    def hideYesButton(self):
        self.yesButton.hide()

    def hideCancelButton(self):
        self.cancelButton.hide()

    def _fit_message(self):
        self.ensurePolished()
        width_limit, height_limit = clamp_size(self, 680, 600)
        text = self.contentLabel
        metrics = text.fontMetrics()
        longest = max(
            (metrics.horizontalAdvance(line) for line in self.content.splitlines()),
            default=0,
        )
        margins = self.body.contentsMargins() + self.viewLayout.contentsMargins()
        padding = margins.left() + margins.right() + self.symbol.width() + 12 + 4
        width = max(390, longest + padding)
        if self._title_bar is not None:
            width = max(width, self._title_bar.preferred_width())

        # 较长的译文按原顺序纵向排列，不截断按钮文字。
        actions_width = (
            self.buttonLayout.sizeHint().width()
            + 2 * self.body.contentsMargins().left()
        )
        if actions_width > width_limit:
            self.buttonLayout.setDirection(QBoxLayout.Direction.TopToBottom)
            self.footer.setStretch(0, 0)
            self.footer.setStretch(1, 1)
        width = min(
            width_limit, max(width, actions_width, self.body.minimumSize().width())
        )
        # QTextEdit 显示前的文档宽度取决于尚未布局的视口，独立测量可避免错行。
        document = text.document().clone()
        document.setTextWidth(max(1, width - padding))
        text.setFixedHeight(math.ceil(document.size().height()) + 2)
        self.viewLayout.activate()
        self.body.activate()
        height = self.body.totalSizeHint().height()
        if height > height_limit:
            text.setFixedHeight(
                max(metrics.height() * 2, text.height() - (height - height_limit))
            )
            self.viewLayout.activate()
            self.body.activate()
            height = self.body.totalSizeHint().height()
        self.setFixedSize(width, height)

    def setVisible(self, visible: bool):
        if visible and not self.isVisible():
            self._fit_message()
            if isinstance(self.symbol, IndeterminateProgressRing):
                self.symbol.start()
        super().setVisible(visible)

    def _ensure_active(self) -> None:
        if self.isVisible():
            self.raise_()
            self.activateWindow()

    def showEvent(self, e):
        # QDialog.exec() 会在显示前临时恢复应用级模态，嵌入宿主时同样要清除。
        self.setWindowModality(Qt.WindowModality.NonModal)
        self.setModal(False)
        super().showEvent(e)
        self._ensure_active()
        QTimer.singleShot(0, self._ensure_active)


class RangeSlider(QWidget):
    """双柄范围滑块（qfluentwidgets 社区版无此控件，自绘实现）。

    - 线性值域 ``[min_value, max_value]``（float）；调用方把值取对数即可
      得到对数刻度滑块（声谱「频率范围」：value = ln(Hz)）。
    - 拖动中持续发 ``rangeChanged``（供实时刷新数字），松手才发
      ``rangeCommitted``（供应用设置）——与其他滑条"拖动看数字、松手
      应用"的语义一致。
    - 两柄间保持最小间距（默认值域跨度的 5%），低柄恒 ≤ 高柄；点击
      轨道空白处吸附最近的柄到点击位置并进入拖动。
    - 仅鼠标交互（拖动/点击轨道）；外观：轨道两端 border 色、选中段
      themeColor，圆形手柄；禁用态整体降透明度。
    - 主题（明暗）切换经 ``theme.changed``、强调色变更经 qfluentwidgets
      ``qconfig.themeColorChanged`` 触发重绘——自绘控件不随 QSS 自动刷新，
      颜色在 paintEvent 现取现用。

    线程性：仅在 UI 线程使用。
    """

    rangeChanged = pyqtSignal(float, float)      # 拖动中（low, high）
    rangeCommitted = pyqtSignal(float, float)    # 松手（low, high）

    _HANDLE_R = 9         # 手柄外圈半径（px）；内圈 themeColor 半径 5
    _GROOVE_H = 4         # 轨道厚度（px）
    _PICK_RADIUS = 14     # 按下时判定手柄的命中半径（px）

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self._min_value = 0.0
        self._max_value = 1.0
        self._low = 0.0
        self._high = 1.0
        self._dragging: Optional[str] = None
        self._hovered: str | None = None
        self._handle_motion = {key: FeedbackMotion(self, 100) for key in ("low", "high")}
        self.setFixedHeight(22)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMouseTracking(True)
        # 自绘控件不随 QSS 自动刷新：主题（明暗）切换与 qfluentwidgets 强调色
        # 变化都要显式重绘，颜色在 paintEvent 里现取现用（与 WaveformDisplay
        # 挂 theme.changed 的模式一致；themeColorChanged 覆盖单独改强调色）
        theme.changed.connect(self.update)
        try:
            from qfluentwidgets.common.config import qconfig

            qconfig.themeColorChanged.connect(self.update)
        except Exception:
            pass

    # ── 值域与取值 ──

    def set_range(self, min_value: float, max_value: float) -> None:
        """设置值域并复位两柄到端点（不发信号）。"""
        if max_value <= min_value:
            return
        self._min_value = float(min_value)
        self._max_value = float(max_value)
        self._low = self._min_value
        self._high = self._max_value
        self.update()

    def _min_span(self) -> float:
        return (self._max_value - self._min_value) * 0.05

    def set_low(self, value: float) -> None:
        self._set_handle("low", value)

    def set_high(self, value: float) -> None:
        self._set_handle("high", value)

    def low(self) -> float:
        return self._low

    def high(self) -> float:
        return self._high

    def set_values(self, low: float, high: float, emit: bool = False) -> None:
        """同时设置两柄（钳制到值域与最小间距）；emit=True 时发两个信号。"""
        lo = max(self._min_value, min(self._max_value, float(low)))
        hi = max(self._min_value, min(self._max_value, float(high)))
        if hi - lo < self._min_span():
            # 间距不足：以中点对撑到最小间距（仍钳在值域内）
            mid = (lo + hi) / 2.0
            half = self._min_span() / 2.0
            lo = max(self._min_value, mid - half)
            hi = min(self._max_value, lo + self._min_span())
            lo = hi - self._min_span()
        if lo == self._low and hi == self._high:
            return
        self._low, self._high = lo, hi
        self.update()
        if emit:
            self.rangeChanged.emit(self._low, self._high)
            self.rangeCommitted.emit(self._low, self._high)

    def _set_handle(self, which: str, value: float) -> None:
        value = max(self._min_value, min(self._max_value, float(value)))
        if which == "low":
            self._low = min(value, self._high - self._min_span())
            self._low = max(self._low, self._min_value)
        else:
            self._high = max(value, self._low + self._min_span())
            self._high = min(self._high, self._max_value)
        self.update()

    # ── 坐标换算 ──

    def _value_to_x(self, value: float) -> float:
        span = self._max_value - self._min_value
        frac = 0.0 if span <= 0 else (value - self._min_value) / span
        margin = self._HANDLE_R + 2.0
        return margin + frac * (self.width() - 2.0 * margin)

    def _x_to_value(self, x: float) -> float:
        margin = self._HANDLE_R + 2.0
        usable = max(1.0, self.width() - 2.0 * margin)
        frac = (x - margin) / usable
        frac = max(0.0, min(1.0, frac))
        return self._min_value + frac * (self._max_value - self._min_value)

    # ── 交互 ──

    def _hover_handle(self, x: float | None) -> None:
        handle = None
        if x is not None and self.isEnabled():
            left = abs(x - self._value_to_x(self._low))
            right = abs(x - self._value_to_x(self._high))
            if min(left, right) <= self._PICK_RADIUS:
                handle = "low" if left <= right else "high"
        if handle != self._hovered:
            self._hovered = handle
            for key, motion in self._handle_motion.items():
                motion.set_active(key == handle)

    def leaveEvent(self, event) -> None:  # noqa: N802
        self._hover_handle(None)
        super().leaveEvent(event)

    def _reset_feedback(self) -> None:
        self._dragging = self._hovered = None
        for motion in self._handle_motion.values():
            motion.set_active(False, animate=False)

    def hideEvent(self, event) -> None:  # noqa: N802
        self._reset_feedback()
        super().hideEvent(event)

    def changeEvent(self, event) -> None:  # noqa: N802
        if event.type() == QEvent.Type.EnabledChange and not self.isEnabled():
            self._reset_feedback()
        super().changeEvent(event)

    def mousePressEvent(self, event) -> None:
        if event.button() != Qt.MouseButton.LeftButton:
            super().mousePressEvent(event)
            return
        x = float(event.position().x())
        low_x, high_x = self._value_to_x(self._low), self._value_to_x(self._high)
        d_low, d_high = abs(x - low_x), abs(x - high_x)
        if d_low <= self._PICK_RADIUS and d_low <= d_high:
            self._dragging = "low"
            self._set_handle("low", self._x_to_value(x))
        elif d_high <= self._PICK_RADIUS:
            self._dragging = "high"
            self._set_handle("high", self._x_to_value(x))
        else:
            # 点轨道空白：吸附较近的柄到点击处再拖动
            self._dragging = "low" if d_low < d_high else "high"
            self._set_handle(self._dragging, self._x_to_value(x))
        self.rangeChanged.emit(self._low, self._high)

    def mouseMoveEvent(self, event) -> None:
        if self._dragging is None:
            self._hover_handle(float(event.position().x()))
            super().mouseMoveEvent(event)
            return
        self._set_handle(self._dragging, self._x_to_value(float(event.position().x())))
        self.rangeChanged.emit(self._low, self._high)

    def mouseReleaseEvent(self, event) -> None:
        if self._dragging is not None:
            self._dragging = None
            inside = self.rect().contains(event.pos())
            self._hover_handle(event.position().x() if inside else None)
            self.update()
            self.rangeCommitted.emit(self._low, self._high)
            return
        super().mouseReleaseEvent(event)

    # ── 绘制 ──

    def paintEvent(self, _event) -> None:
        """配色逐项对齐 qfluentwidgets Slider / SliderHandle（明暗两套）。

        - 轨道底色：深色 rgba(255,255,255,115) / 浅色 rgba(0,0,0,100)；
        - 选中段：themeColor；
        - 手柄外圈：深色 (69,69,69) / 浅色白（描边黑 90/25）；
          内圈 themeColor 半径 5，悬停放大至 6，拖动时缩至 4。
        颜色在 paint 时现取（isDarkTheme/themeColor），主题切换经
        __init__ 挂的 theme.changed / themeColorChanged 触发重绘。
        禁用态整体降透明度（随所在 FluentGroupBox 一起被禁用时与
        qfluentwidgets 控件的变淡观感一致）。
        """
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        cy = self.height() / 2.0
        low_x, high_x = self._value_to_x(self._low), self._value_to_x(self._high)

        is_dark = isDarkTheme()
        enabled = self.isEnabled()
        groove = QColor(255, 255, 255, 115) if is_dark else QColor(0, 0, 0, 100)
        outer = QColor(69, 69, 69) if is_dark else QColor(255, 255, 255)
        outer_pen = QColor(0, 0, 0, 90 if is_dark else 25)
        accent = themeColor()
        if not enabled:
            groove.setAlpha(max(1, groove.alpha() // 2))
            outer_pen.setAlpha(max(1, outer_pen.alpha() // 2))
            accent = QColor(accent)
            accent.setAlpha(110)

        x_min, x_max = self._value_to_x(self._min_value), self._value_to_x(self._max_value)
        pen_track = QPen(groove, self._GROOVE_H)
        pen_track.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(pen_track)
        painter.drawLine(QPointF(x_min, cy), QPointF(x_max, cy))
        painter.setPen(QPen(accent, self._GROOVE_H, Qt.PenStyle.SolidLine,
                            Qt.PenCapStyle.RoundCap))
        painter.drawLine(QPointF(low_x, cy), QPointF(high_x, cy))

        # 两柄接近时把正在操作的一个画在上层。只改变内圈半径，
        # 命中范围、坐标映射和提交信号仍跟随真实数值。
        handles = (("low", low_x), ("high", high_x))
        if (self._dragging or self._hovered) == "low":
            handles = handles[::-1]
        for key, x in handles:
            painter.setPen(QPen(outer_pen, 1))
            painter.setBrush(outer)
            painter.drawEllipse(QPointF(x, cy), float(self._HANDLE_R), float(self._HANDLE_R))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(accent)
            radius = 4.0 if key == self._dragging else 5.0 + self._handle_motion[key].currentValue()
            painter.drawEllipse(QPointF(x, cy), radius, radius)


def make_message_box(
    parent: Optional[QWidget],
    title: str,
    content: str,
    *,
    buttons: Sequence[str] | None = None,
    default: int = 0,
    icon: FluentIcon | None = FluentIcon.INFO,
) -> FluentMessageBox:
    """构建 Fluent 消息对话框（供各 message_* 封装与 winrt 引导复用）。"""
    return FluentMessageBox(
        title,
        content,
        _resolve_window(parent),
        buttons=buttons,
        default=default,
        icon=icon,
    )


class FluentGroupBox(SimpleCardWidget):
    """受 qfluentwidgets 主题管理的"分组框"，替代原生 ``QGroupBox``。

    qfluentwidgets 不提供 GroupBox，而原生 QGroupBox 在 Win10 深色模式下标题
    会渲染为黑字、边框不跟随主题。``SimpleCardWidget`` 是受主题管理的卡片容器，
    深/浅色自动切换。本类在卡片顶部加一个标题标签，并暴露 ``contentLayout``
    供调用方添加内容。

    迁移方式：把
        gb = QGroupBox(title, parent)
        lay = QVBoxLayout(gb)
    改为
        gb = FluentGroupBox(title, parent)
        lay = gb.contentLayout
    其余 ``lay.addWidget(...)`` 调用保持不变。
    """

    def __init__(self, title: str = "", parent: Optional[QWidget] = None):
        super().__init__(parent)
        self._rootLayout = QVBoxLayout(self)
        self._rootLayout.setContentsMargins(14, 10, 14, 12)
        self._rootLayout.setSpacing(8)

        self._titleLabel = StrongBodyLabel(title, self)
        self._rootLayout.addWidget(self._titleLabel)
        if not title:
            self._titleLabel.hide()

        # 内容布局：调用方往这里加控件（替代原 QVBoxLayout(group_box)）
        self.contentLayout = QVBoxLayout()
        self.contentLayout.setContentsMargins(0, 0, 0, 0)
        self.contentLayout.setSpacing(6)
        self._rootLayout.addLayout(self.contentLayout)

    def setTitle(self, text: str) -> None:
        self._titleLabel.setText(text)
        self._titleLabel.setVisible(bool(text))

    def title(self) -> str:
        return self._titleLabel.text()


def dialog_button_row(
    dialog: QDialog,
    *,
    ok_text: Optional[str] = None,
    cancel_text: Optional[str] = None,
) -> tuple[QLayout, PrimaryPushButton, PushButton]:
    """构建一行 Fluent 的"确定/取消"按钮，替代原生 ``QDialogButtonBox``。

    原生 QDialogButtonBox 内部是原生 QPushButton，在 Win10 深色模式下不跟随
    主题；改用 qfluentwidgets ``PrimaryPushButton`` / ``PushButton`` 受主题管理。

    Returns:
        (按钮行布局, 确定按钮, 取消按钮)。确定/取消已分别连到
        ``dialog.accept`` / ``dialog.reject``，调用方把布局加入对话框即可。
    """
    row = QHBoxLayout()
    row.setSpacing(8)
    row.addStretch(1)
    # 默认按钮在创建时翻译，调用方显式传入的文字保持原样。
    if ok_text is None:
        ok_text = QCoreApplication.translate("FluentDialogs", "确定")
    if cancel_text is None:
        cancel_text = QCoreApplication.translate("FluentDialogs", "取消")
    ok_btn = PrimaryPushButton(ok_text)
    cancel_btn = PushButton(cancel_text)
    style_action_button(ok_btn)
    style_action_button(cancel_btn)
    ok_btn.clicked.connect(dialog.accept)
    cancel_btn.clicked.connect(dialog.reject)
    row.addWidget(ok_btn)
    row.addWidget(cancel_btn)
    return row, ok_btn, cancel_btn


def _resolve_window(parent: Optional[QWidget]) -> Optional[QWidget]:
    """把传入的父控件解析为其顶层窗口。

    Fluent 对话框需要一个顶层窗口作为定位锚点。这里：
    1. 优先返回传入控件的顶层窗口（让弹窗相对整窗居中）；
    2. parent 为 None 或无有效窗口时，回退到当前活动窗口 / 首个可见顶层窗口，
       避免 ``QMessageBox(None)`` 旧用法迁移后因 None parent 崩溃。
    """
    if parent is not None:
        try:
            win = parent.window()
            if win is not None:
                return win
        except Exception:
            pass

    app = QApplication.instance()
    if app is not None:
        active = app.activeWindow()
        if active is not None:
            return active
        for w in app.topLevelWidgets():
            if w.isVisible():
                return w
    return parent


def _show_notice(
    parent: Optional[QWidget],
    title: str,
    content: str,
    *,
    ok_text: Optional[str] = None,
    copyable: bool = False,
    icon: FluentIcon,
) -> None:
    w = make_message_box(parent, title, content, icon=icon)
    if ok_text is not None:
        w.yesButton.setText(ok_text)
    w.hideCancelButton()
    w.setContentCopyable(copyable)
    w.exec()
    w.deleteLater()


message_info = partial(_show_notice, icon=FluentIcon.INFO)
message_warning = partial(_show_notice, icon=FluentIcon.FLAG)
message_error = partial(_show_notice, icon=FluentIcon.CANCEL)


def message_question(
    parent: Optional[QWidget],
    title: str,
    content: str,
    *,
    yes_text: Optional[str] = None,
    no_text: Optional[str] = None,
    default_cancel: bool = False,
    copyable: bool = False,
) -> bool:
    """是/否确认。替代 ``QMessageBox.question``。

    Args:
        default_cancel: True 时把焦点放在"取消"按钮（用于删除等危险操作，
            避免回车误触确定）。

    Returns:
        True 表示用户点击了"是/确定"，False 表示取消或关闭。
    """
    w = make_message_box(
        parent,
        title,
        content,
        default=int(default_cancel),
        icon=FluentIcon.QUESTION,
    )
    if yes_text is not None:
        w.yesButton.setText(yes_text)
    if no_text is not None:
        w.cancelButton.setText(no_text)
    w.setContentCopyable(copyable)
    accepted = bool(w.exec())
    w.deleteLater()
    return accepted


def message_choice(
    parent: Optional[QWidget],
    title: str,
    content: str,
    buttons: Sequence[str],
    *,
    default: int = 0,
) -> int:
    """按传入顺序显示选项。主题色按钮与默认焦点指向同一项。

    返回被点击按钮的原始索引，关闭窗口或按 Esc 返回 -1。
    """
    w = make_message_box(
        parent,
        title,
        content,
        buttons=buttons,
        default=default,
        icon=FluentIcon.QUESTION,
    )
    w.exec()
    w.deleteLater()
    return w.chosen_index


def message_busy(
    parent: Optional[QWidget],
    title: str,
    content: str,
) -> FluentMessageBox:
    """构建一个无按钮的"忙碌/请稍候"普通弹窗（不在此处 exec）。

    替代 ``QMessageBox`` + ``setStandardButtons(NoButton)`` 的用法：调用方拿到
    返回的弹窗后自行 ``exec()`` 等待，并在后台完成时调用其 ``accept()`` 关闭；
    等待期间其他窗口仍可正常操作。
    """
    w = make_message_box(parent, title, content, icon=None)
    w.hideYesButton()
    w.hideCancelButton()
    if w._title_bar is not None:
        w._title_bar.close_button.hide()
    return w
