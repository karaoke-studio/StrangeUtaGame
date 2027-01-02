"""Shared workbench surfaces for the main window and its editing tools."""

from __future__ import annotations

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QColor, QFont
from PyQt6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import PushButton

from strange_uta_game.frontend.dialog_title_bar import AppDialog
from strange_uta_game.frontend.font_utils import ui_font
from strange_uta_game.frontend.theme import theme

SHELL_LIGHT = "#eef0f4"
SHELL_DARK = "#131418"
PANEL_LIGHT = "#fcfdfe"
PANEL_DARK = "#1e2025"
EDGE_LIGHT = "#dfe3ea"
EDGE_DARK = "#33363d"


def ink() -> QColor:
    return QColor("#eaebf0" if theme.is_dark else "#21242c")


def muted() -> QColor:
    return QColor("#b0b3be" if theme.is_dark else "#5d6473")


def panel_color() -> str:
    return PANEL_DARK if theme.is_dark else PANEL_LIGHT


def edge_color() -> str:
    return EDGE_DARK if theme.is_dark else EDGE_LIGHT


def workbench_style() -> str:
    shell = SHELL_DARK if theme.is_dark else SHELL_LIGHT
    warning = "#ffbe77" if theme.is_dark else "#a34a00"
    return f"""
        QWidget#workbenchWindow {{ background: {shell}; }}
        QFrame#editorCard {{
            background: {panel_color()}; border: 1px solid {edge_color()}; border-radius: 10px;
        }}
        QFrame#separator {{ background: {edge_color()}; border: none; }}
        QLabel#heading, QLabel#original, QLabel#glyph {{ color: {ink().name()}; }}
        QLabel#caption {{ color: {muted().name()}; }}
        QLabel#warning {{ color: {warning}; }}
    """


def editor_card(padding: int = 16, spacing: int = 10) -> tuple[QFrame, QVBoxLayout]:
    card = QFrame()
    card.setObjectName("editorCard")
    body = QVBoxLayout(card)
    body.setContentsMargins(padding, padding, padding, padding)
    body.setSpacing(spacing)
    return card, body


def separator() -> QFrame:
    line = QFrame()
    line.setObjectName("separator")
    line.setFixedHeight(1)
    return line


def editor_label(
    text: str, role: str = "caption", size: int = 10, bold: bool = False
) -> QLabel:
    label = QLabel()
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setText(text)
    label.setObjectName(role)
    label.setFont(ui_font(size, QFont.Weight.DemiBold if bold else QFont.Weight.Normal))
    return label


class SourceLabel(QLabel):
    """Long selections must not dictate the minimum width of the dialog."""

    def __init__(self, source: str):
        super().__init__()
        self.setObjectName("original")
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setFont(ui_font(14, QFont.Weight.DemiBold))
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.setAccessibleName(source)
        self.setToolTip(Qt.convertFromPlainText(source))
        self.setText(source)

    def resizeEvent(self, event):  # noqa: N802
        super().resizeEvent(event)
        self.setText(
            self.fontMetrics().elidedText(
                self.accessibleName(), Qt.TextElideMode.ElideRight, self.width()
            )
        )


class EditorDialog(AppDialog):
    """Window caption, theme, margins and action row shared by editing dialogs."""

    def __init__(self, parent, title: str):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setObjectName("workbenchWindow")
        self.setFont(ui_font(10))
        self.body = QVBoxLayout(self)
        self._install_title_bar()
        self.body.setContentsMargins(24, 10 if self._title_bar else 20, 24, 20)
        self.body.setSpacing(14)
        self._apply_theme()
        theme.changed.connect(self._apply_theme)

    def add_title_action(self, widget: QWidget, fallback: QHBoxLayout):
        """Use the first content row when the OS draws its own caption."""
        if self._title_bar is not None:
            self._title_bar.actions.addWidget(widget)
        else:
            fallback.addStretch()
            fallback.addWidget(widget)

    def _apply_theme(self):
        self.setStyleSheet(workbench_style())

    def add_actions(self, leading: QWidget, *buttons: PushButton):
        row = QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(leading)
        row.addStretch()
        for button in buttons:
            button.setAutoDefault(False)
            button.setMinimumWidth(max(88, button.sizeHint().width()))
            row.addWidget(button)
        self.body.addLayout(row)
        # Fluent resets checkbox minimums when the theme changes. Reserve the
        # footer's natural width without overriding longer translated content.
        self.body.addStrut(row.sizeHint().width())
