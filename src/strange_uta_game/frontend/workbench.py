"""Shared workbench surfaces for the main window and its editing tools."""

from __future__ import annotations

from collections.abc import Sequence

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QColor, QFont
from PyQt6.QtWidgets import (
    QBoxLayout,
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
from strange_uta_game.frontend.ui_motion import ActionButton, PrimaryActionButton


def workbench_style() -> str:
    colors = theme.colors
    return f"""
        QWidget#workbenchWindow {{ background: {colors.workspace_bg.name()}; }}
        QFrame#editorCard {{
            background: {colors.workspace_card.name()}; border: 1px solid {colors.workspace_border.name()}; border-radius: 10px;
        }}
        QFrame#separator {{ background: {colors.workspace_border.name()}; border: none; }}
        QLabel#heading, QLabel#original, QLabel#glyph {{ color: {colors.workspace_text.name()}; }}
        QTextEdit#messageBody {{
            border: none; padding: 0; background: transparent; color: {colors.workspace_text.name()};
        }}
        QListWidget#warningList {{
            background: transparent; border: none; outline: none; color: {colors.workspace_text.name()};
        }}
        QListWidget#warningList::item {{ padding: 7px 10px; border-radius: 6px; }}
        QListWidget#warningList::item:hover {{
            background: {colors.workspace_hover.name(QColor.NameFormat.HexArgb)};
        }}
        QListWidget#warningList::item:selected {{
            background: {colors.workspace_selection.name(QColor.NameFormat.HexArgb)};
            color: {colors.workspace_text.name()};
        }}
        QLabel#caption {{ color: {colors.workspace_secondary.name()}; }}
        QLabel#warning {{ color: {colors.workspace_warning.name()}; }}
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

    def add_actions(self, leading: QWidget | None, *buttons: PushButton):
        row = QHBoxLayout()
        row.setSpacing(8)
        if leading is not None:
            row.addWidget(leading)
        row.addStretch()
        for button in buttons:
            button.setAutoDefault(False)
            style_action_button(button)
            row.addWidget(button)
        self.body.addLayout(row)
        # Fluent resets checkbox minimums when the theme changes. Reserve the
        # footer's natural width without overriding longer translated content.
        self.body.addStrut(row.sizeHint().width())


def style_action_button(button: PushButton):
    """Keep translated dialog actions at their natural width with a shared minimum."""
    button.setMinimumWidth(max(88, button.sizeHint().width()))
    button.setAttribute(Qt.WidgetAttribute.WA_LayoutUsesWidgetRect)


class ActionDialog(EditorDialog):
    """Shared content card and footer for prompts, selectors and update dialogs."""

    def __init__(self, parent, title: str, actions: Sequence[str], default: int = 0):
        super().__init__(parent, title)
        self.card, self.viewLayout = editor_card(16, 12)
        self.body.addWidget(self.card, 1)
        self.footer = QHBoxLayout()
        self.footer.setSpacing(8)
        self.footer.addStretch(1)
        self.buttonLayout = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self.buttonLayout.setSpacing(8)
        self.footer.addLayout(self.buttonLayout)
        self.body.addLayout(self.footer)

        if not actions:
            raise ValueError("A dialog needs at least one action")
        self.chosen_index = -1
        self.action_buttons = []
        if not 0 <= default < len(actions):
            default = 0
        for i, text in enumerate(actions):
            button_type = PrimaryActionButton if i == default else ActionButton
            button = button_type(text, self)
            style_action_button(button)
            button.clicked.connect(lambda _checked=False, index=i: self._choose(index))
            self.buttonLayout.addWidget(button)
            self.action_buttons.append(button)
        self.yesButton = self.action_buttons[0]
        self.cancelButton = self.action_buttons[-1]
        self.action_buttons[default].setDefault(True)
        self.action_buttons[default].setFocus()

    def fit_action_row(self, width_limit: int) -> int:
        """Stack long translations in reading order if the row would overflow."""
        self.buttonLayout.setDirection(QBoxLayout.Direction.LeftToRight)
        margins = self.body.contentsMargins()
        width = self.buttonLayout.sizeHint().width() + margins.left() + margins.right()
        stacked = width > width_limit
        if stacked:
            self.buttonLayout.setDirection(QBoxLayout.Direction.TopToBottom)
        self.footer.setStretch(0, int(not stacked))
        self.footer.setStretch(1, int(stacked))
        return min(width, width_limit)

    def _choose(self, index: int):
        self.chosen_index = index
        if len(self.action_buttons) > 1 and index == len(self.action_buttons) - 1:
            self.reject()
        else:
            self.accept()
