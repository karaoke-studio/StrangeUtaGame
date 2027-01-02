"""Kirakara 导出对齐助手：每页一张卡片，只编辑本次对话框的草稿。"""

from typing import Optional

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QButtonGroup,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLayout,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    PrimaryPushButton,
    PushButton,
    RadioButton,
    ScrollArea,
    SimpleCardWidget,
    StrongBodyLabel,
    TransparentPushButton,
    setCustomStyleSheet,
)

from strange_uta_game.backend.infrastructure.exporters.kasugamuki_romaji_exporter import (
    KirakaraPage,
    KirakaraPageOverrides,
    valid_page_overrides,
)
from strange_uta_game.frontend.dialog_title_bar import AppDialog
from strange_uta_game.frontend.theme import theme
from strange_uta_game.frontend.window_sizing import fit_min_size, fit_to_screen


def _columns(grid: QGridLayout) -> None:
    grid.setColumnStretch(0, 1)
    grid.setHorizontalSpacing(8)
    for column in (1, 2, 3):
        grid.setColumnMinimumWidth(column, 56)


class _KirakaraPageCard(SimpleCardWidget):
    alignment_changed = pyqtSignal(int, str)
    reset_requested = pyqtSignal(int)

    def __init__(self, index: int, page: KirakaraPage, alignment: str, parent=None):
        super().__init__(parent)
        self._index = index
        self._page = page
        self._alignment = alignment
        self._buttons = []
        self._groups = []
        grid = QGridLayout(self)
        grid.setContentsMargins(12, 12, 12, 12)
        grid.setVerticalSpacing(8)
        _columns(grid)

        heading = QWidget()
        row = QHBoxLayout(heading)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)
        row.addWidget(
            StrongBodyLabel(
                self.tr("第 {page} 页 · {count} 行").format(
                    page=index + 1, count=len(page.sentences)
                )
            )
        )
        self._marker = CaptionLabel()
        marker_style = "CaptionLabel { color: --ThemeColorPrimary; }"
        setCustomStyleSheet(self._marker, marker_style, marker_style)
        row.addWidget(self._marker)
        row.addStretch()
        self._reset = TransparentPushButton(self.tr("恢复自动"))
        self._reset.clicked.connect(lambda: self.reset_requested.emit(self._index))
        row.addWidget(self._reset)
        grid.addWidget(heading, 0, 0)

        divider = QFrame()
        divider.setFrameShape(QFrame.Shape.HLine)
        divider.setFixedHeight(1)
        grid.addWidget(divider, 1, 0, 1, 4)
        for index, sentence in enumerate(page.sentences):
            lyric = BodyLabel(sentence.text)
            lyric.setTextFormat(Qt.TextFormat.PlainText)
            lyric.setWordWrap(True)
            lyric.setMinimumWidth(0)
            lyric.setMinimumHeight(30)
            grid.addWidget(lyric, index + 2, 0)
            if index >= 4:
                fallback = CaptionLabel(self.tr("播放器默认"))
                fallback.setAlignment(Qt.AlignmentFlag.AlignCenter)
                grid.addWidget(fallback, index + 2, 1, 1, 3)
                continue
            group = QButtonGroup(self)
            buttons = {}
            for column, key in enumerate("LCR", 1):
                button = RadioButton()
                group.addButton(button)
                button.clicked.connect(
                    lambda _checked=False, row=index, key=key: self._change(row, key)
                )
                grid.addWidget(button, index + 2, column, Qt.AlignmentFlag.AlignCenter)
                buttons[key] = button
            self._groups.append(group)
            self._buttons.append(buttons)
        self.set_alignment(alignment)

    def _change(self, row: int, key: str) -> None:
        value = list(self._alignment)
        value[row] = key
        self.alignment_changed.emit(self._index, "".join(value))

    def set_alignment(self, alignment: str) -> None:
        self._alignment = alignment
        self._marker.setText(f"【>{alignment}】")
        self._reset.setEnabled(alignment != self._page.alignment)
        for row, buttons in enumerate(self._buttons):
            buttons[alignment[row]].setChecked(True)


class KirakaraPageDialog(AppDialog):
    def __init__(
        self,
        pages: list[KirakaraPage],
        overrides: Optional[KirakaraPageOverrides] = None,
        parent=None,
    ):
        super().__init__(parent)
        self.setWindowTitle(self.tr("分页设置助手"))
        self.setStyleSheet(f"QDialog {{ background: {theme.bg_primary.name()}; }}")
        self._pages = list(pages)
        self._overrides = valid_page_overrides(self._pages, overrides)
        self._cards = []
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(10)

        heading = QWidget()
        columns = QGridLayout(heading)
        columns.setContentsMargins(12, 0, 16, 0)
        _columns(columns)
        columns.addWidget(StrongBodyLabel(self.tr("分页 / 歌词")), 0, 0)
        for column, text in enumerate(
            [self.tr("左对齐"), self.tr("居中"), self.tr("右对齐")], 1
        ):
            label = StrongBodyLabel(text)
            label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            columns.addWidget(label, 0, column)
        layout.addWidget(heading)

        scroll = ScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setStyleSheet("QScrollArea { border: none; background: transparent; }")
        content = QWidget()
        content.setObjectName("kirakaraPageCards")
        content.setStyleSheet("#kirakaraPageCards { background: transparent; }")
        cards = QVBoxLayout(content)
        cards.setContentsMargins(0, 0, 4, 0)
        cards.setSpacing(10)
        cards.setSizeConstraint(QLayout.SizeConstraint.SetMinAndMaxSize)
        for index, page in enumerate(self._pages):
            card = _KirakaraPageCard(
                index, page, self._overrides.get(page.key, page.alignment), content
            )
            card.alignment_changed.connect(self._change)
            card.reset_requested.connect(self._restore_page)
            self._cards.append(card)
            cards.addWidget(card)
        if not self._pages:
            cards.addWidget(CaptionLabel(self.tr("没有可分页的歌词")))
        cards.addStretch()
        scroll.setWidget(content)
        layout.addWidget(scroll, 1)

        footer = QHBoxLayout()
        restore = TransparentPushButton(self.tr("恢复全部自动"))
        restore.setEnabled(bool(self._pages))
        restore.clicked.connect(self._restore_all)
        footer.addWidget(restore)
        footer.addStretch()
        cancel = PushButton(self.tr("取消"))
        cancel.clicked.connect(self.reject)
        footer.addWidget(cancel)
        confirm = PrimaryPushButton(self.tr("确认"))
        confirm.setEnabled(bool(self._pages))
        confirm.clicked.connect(self.accept)
        footer.addWidget(confirm)
        layout.addLayout(footer)
        fit_min_size(self, 480, 320)
        fit_to_screen(self, 640, 780, center=True)

    def _change(self, index: int, alignment: str) -> None:
        page = self._pages[index]
        if alignment == page.alignment:
            self._overrides.pop(page.key, None)
        else:
            self._overrides[page.key] = alignment
        self._cards[index].set_alignment(alignment)

    def _restore_page(self, index: int) -> None:
        page = self._pages[index]
        self._overrides.pop(page.key, None)
        self._cards[index].set_alignment(page.alignment)

    def _restore_all(self) -> None:
        self._overrides.clear()
        for card in self._cards:
            card.set_alignment(card._page.alignment)

    def get_overrides(self) -> KirakaraPageOverrides:
        return dict(self._overrides)
