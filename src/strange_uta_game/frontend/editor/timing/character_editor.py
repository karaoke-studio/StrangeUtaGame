"""Shared presentation for the selection, classic ruby and bulk editors."""

from __future__ import annotations

from PyQt6.QtCore import QCoreApplication, QEvent, QRect, QSignalBlocker, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QFontMetrics, QIntValidator, QPainter, QPen
from PyQt6.QtWidgets import (
    QDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QRadioButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    CheckBox,
    FluentIcon,
    IconWidget,
    LineEdit,
    PrimaryPushButton,
    PushButton,
    RadioButton,
    ScrollArea,
    SingleDirectionScrollArea,
    TransparentPushButton,
    setCustomStyleSheet,
    themeColor,
)

from strange_uta_game.backend.domain.graphemes import grapheme_count, split_graphemes
from strange_uta_game.backend.infrastructure.parsers.inline_format import (
    split_ruby_segments,
)
from strange_uta_game.frontend.font_utils import ui_font
from strange_uta_game.frontend.theme import theme
from strange_uta_game.frontend.window_sizing import available_rect, fit_to_screen

from .editor_title_bar import EditorTitleBar, use_editor_caption


def _tr(text: str) -> str:
    return QCoreApplication.translate("CharacterEditor", text)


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


class EditorDialog(QDialog):
    """Local workbench surfaces, shared by the editors and their dictionary picker."""

    _title_bar: EditorTitleBar | None = None

    def __init__(self, parent, title: str):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setObjectName("characterEditor")
        self.setFont(ui_font(10))
        self.body = QVBoxLayout(self)
        if use_editor_caption():
            self._title_bar = EditorTitleBar(self, _tr("关闭"))
            self.body.setMenuBar(self._title_bar)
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

    def setVisible(self, visible: bool):  # noqa: N802
        if visible and self._title_bar is not None and self.windowHandle() is None:
            # Qt initially includes a system caption in the frame estimate.
            # Resolve it before showing so the extra pixels don't grow the grid.
            requested = self.size()
            self.winId()
            self.resize(requested)
        super().setVisible(visible)

    def nativeEvent(self, event_type, message):  # noqa: N802
        if self._title_bar is not None:
            return self._title_bar.native_event(message)
        return False, 0

    def _apply_theme(self):
        dark = theme.is_dark
        shell = "#131418" if dark else "#eef0f4"
        card = "#1e2025" if dark else "#fcfdfe"
        edge = "#33363d" if dark else "#dfe3ea"
        ink = "#eaebf0" if dark else "#21242c"
        secondary = "#b0b3be" if dark else "#5d6473"
        warning = "#ffbe77" if dark else "#a34a00"
        self.setStyleSheet(f"""
            QDialog#characterEditor {{ background: {shell}; }}
            QFrame#editorCard {{
                background: {card}; border: 1px solid {edge}; border-radius: 10px;
            }}
            QFrame#separator {{ background: {edge}; border: none; }}
            QLabel#heading, QLabel#original, QLabel#glyph {{ color: {ink}; }}
            QLabel#caption {{ color: {secondary}; }}
            QLabel#warning {{ color: {warning}; }}
        """)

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


class _RubyStrip(QWidget):
    """One scrollable strip. Measure each reading independently of its base glyph."""

    activated = pyqtSignal(int)

    def __init__(self):
        super().__init__()
        self._cells: list[tuple[QRect, str, str, bool]] = []
        self._ruby_font = ui_font(10)
        self._glyph_font = ui_font(15, QFont.Weight.DemiBold)
        self.setFixedHeight(56)
        self.active = -1

    def set_items(self, items: list[tuple[str, list[str], bool]]):
        ruby = QFontMetrics(self._ruby_font)
        glyph = QFontMetrics(self._glyph_font)
        self._cells.clear()
        x = 0
        for char, parts, linked in items:
            reading = "·".join(parts)
            width = max(
                34,
                ruby.horizontalAdvance(reading) + 12,
                glyph.horizontalAdvance(char) + 12,
            )
            self._cells.append(
                (QRect(x, 0, width, self.height()), char, reading, linked)
            )
            x += width + (0 if linked else 10)
        self.setFixedWidth(self._cells[-1][0].right() + 1 if items else 0)
        self.setAccessibleName(
            " ".join(f"{c} [{','.join(parts)}]" for c, parts, _ in items)
        )
        self.update()

    def paintEvent(self, event):  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        ink = QColor("#eaebf0" if theme.is_dark else "#21242c")
        secondary = QColor("#b0b3be" if theme.is_dark else "#5d6473")
        accent = themeColor()
        tint = QColor(accent)
        tint.setAlpha(36 if theme.is_dark else 22)
        previous = False
        for i, (rect, char, reading, linked) in enumerate(self._cells):
            if rect.intersects(event.rect()):
                if i == self.active:
                    painter.setPen(Qt.PenStyle.NoPen)
                    painter.setBrush(tint)
                    painter.drawRoundedRect(rect.adjusted(1, 0, -1, -2), 5, 5)
                painter.setFont(self._ruby_font)
                painter.setPen(secondary)
                painter.drawText(
                    rect.adjusted(0, 0, 0, -36), Qt.AlignmentFlag.AlignCenter, reading
                )
                painter.setFont(self._glyph_font)
                painter.setPen(ink)
                painter.drawText(
                    rect.adjusted(0, 19, 0, -6), Qt.AlignmentFlag.AlignCenter, char
                )
                if previous or linked:
                    painter.setPen(QPen(accent, 2, cap=Qt.PenCapStyle.RoundCap))
                    painter.drawLine(
                        rect.left() + (0 if previous else 5),
                        52,
                        rect.right() + (1 if linked else -5),
                        52,
                    )
            previous = linked

    def mousePressEvent(self, event):  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            for i, (rect, *_) in enumerate(self._cells):
                if rect.contains(event.pos()):
                    self.activated.emit(i)
                    return
        super().mousePressEvent(event)

    def highlight(self, index: int):
        self.active = index
        self.update()
        return self._cells[index][0] if 0 <= index < len(self._cells) else None


class RubyPreview(QFrame):
    """Preview parsed readings, including explicit pauses and links between glyphs."""

    def __init__(self, parent):
        super().__init__(parent)
        self.setObjectName("editorCard")
        layout = QHBoxLayout(self)
        layout.setContentsMargins(16, 5, 16, 5)
        layout.setSpacing(14)
        layout.addWidget(editor_label(_tr("注音预览"), "heading", 10, True))
        self._scroll = SingleDirectionScrollArea(self, Qt.Orientation.Horizontal)
        self._scroll.setStyleSheet(
            "QScrollArea { border: none; background: transparent; }"
        )
        self._scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._scroll.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._scroll.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.strip = _RubyStrip()
        self._scroll.setWidget(self.strip)
        self.strip.setAutoFillBackground(False)
        self._scroll.setFixedHeight(self.strip.height() + 14)
        layout.addWidget(self._scroll, 1)

    def set_items(self, items):
        self.strip.set_items(items)
        self.setVisible(bool(items))
        self.focus_cell(self.strip.active)

    def focus_cell(self, index: int):
        rect = self.strip.highlight(index)
        if rect is not None:
            self._scroll.ensureVisible(rect.center().x(), 0, rect.width() // 2 + 6, 0)


def _field(parent):
    edit = LineEdit(parent)

    def rules(bg, border, hover, focus):
        return f"""
            LineEdit {{
                background: {bg}; border: 1px solid {border}; border-radius: 5px;
            }}
            LineEdit:hover {{ border-color: {hover}; }}
            LineEdit:focus {{ background: {focus}; border-color: {hover}; }}
        """

    setCustomStyleSheet(
        edit,
        rules("#f2f4f7", "#d8dce4", "#adb5c4", "#ffffff"),
        rules("#17181d", "#383b45", "#575d6a", "#15161a"),
    )
    return edit


def _columns(container, glyph, ruby, count, link):
    """Keep the header and the scrolling body on the same column grid."""
    row = QHBoxLayout(container)
    row.setContentsMargins(0, 0, 0, 0)
    row.setSpacing(12)
    glyph.setFixedWidth(62)
    glyph.setAlignment(Qt.AlignmentFlag.AlignCenter)
    count.setFixedWidth(78)
    count.setAlignment(Qt.AlignmentFlag.AlignCenter)
    link_cell = QWidget()
    link_box = QHBoxLayout(link_cell)
    link_box.setContentsMargins(0, 0, 0, 0)
    link_box.addWidget(link, alignment=Qt.AlignmentFlag.AlignCenter)
    link_cell.setFixedWidth(90)
    row.addWidget(glyph)
    row.addWidget(ruby, 1)
    row.addWidget(count)
    row.addWidget(link_cell)


def radio_split_mode(radio_direct: QRadioButton, radio_by_char: QRadioButton) -> str:
    """读取分段方式单选组的当前选择。

    解析写回必须用本函数取 radio 实时值并显式传给 parse_ruby_text，
    不能依赖落盘配置——配置在 _save_ruby_split_mode 之前还是旧值，
    会造成预览与写回分段方式不一致。
    """
    if radio_direct.isChecked():
        return "direct"
    if radio_by_char.isChecked():
        return "char"
    return "mora"


class CharacterEditorDialog(EditorDialog):
    """Common controls and editable draft. The callers own all project writes."""

    def __init__(
        self, parent, title: str, source: str, mode: str, *, bulk: bool = False
    ):
        super().__init__(parent, title)
        self._bulk = bulk
        self._source_count = grapheme_count(source)
        self._char_rows: list[tuple[QLabel, LineEdit, LineEdit, CheckBox]] = []
        self._draft_edited = False
        self._building_rows = False
        self._auto_height: int | None = None

        self._build_fields(source)
        self._build_grid(mode)
        self._preview = RubyPreview(self)
        self._preview.strip.setCursor(Qt.CursorShape.PointingHandCursor)
        self._preview.strip.activated.connect(self._focus_ruby)
        self._preview.strip.setToolTip(
            _tr("点击字符，编辑对应的注音。下划线表示连词。")
        )
        self.body.addWidget(self._preview)

        self.chk_register = CheckBox(_tr("加入读音词典"), self)
        self.btn_query = PushButton(FluentIcon.DICTIONARY, _tr("查询候补字典"), self)
        self.btn_exec = PrimaryPushButton(
            _tr("全部替换") if bulk else _tr("确定"), self
        )
        self.btn_exec.setDefault(True)
        cancel = PushButton(_tr("关闭") if bulk else _tr("取消"), self)
        cancel.clicked.connect(self.reject)
        self.add_actions(self.chk_register, self.btn_query, self.btn_exec, cancel)
        self.edit_new_chars.textChanged.connect(self._rebuild_rows_on_text_change)

    def _build_fields(self, source: str):
        if self._bulk:
            self.btn_switch_normal = TransparentPushButton(
                FluentIcon.SYNC, _tr("切换为普通"), self
            )
            switch = self.btn_switch_normal
        else:
            self.btn_switch_bulk = TransparentPushButton(
                FluentIcon.SYNC, _tr("转为批量"), self
            )
            switch = self.btn_switch_bulk
        switch.setAutoDefault(False)

        form = QGridLayout()
        form.setHorizontalSpacing(14)
        form.setVerticalSpacing(6)
        form.setColumnStretch(0, 1)
        form.setColumnStretch(2, 1)
        left = QHBoxLayout()
        left.addWidget(editor_label(_tr("搜索词") if self._bulk else _tr("原文")))
        left.addStretch()
        if self._bulk:
            self.lbl_match = editor_label("", "heading", 10, True)
            left.addWidget(self.lbl_match)
            self.edit_word = _field(self)
            self.edit_word.setText(source)
            self.edit_word.setAccessibleName(_tr("搜索词"))
            self.edit_word.setPlaceholderText(_tr("输入要搜索的词"))
            self.edit_word.setClearButtonEnabled(True)
            self.edit_word.setFont(ui_font(12))
            form.addWidget(self.edit_word, 1, 0)
        else:
            self._original = SourceLabel(source)
            form.addWidget(self._original, 1, 0)
        form.addLayout(left, 0, 0)
        arrow = IconWidget(FluentIcon.RIGHT_ARROW, self)
        arrow.setFixedSize(16, 16)
        form.addWidget(arrow, 1, 1, Qt.AlignmentFlag.AlignCenter)

        caption = _tr("替换为") if self._bulk else _tr("新字符")
        right = QHBoxLayout()
        right.addWidget(editor_label(caption))
        self.add_title_action(switch, right)
        form.addLayout(right, 0, 2)
        self.edit_new_chars = _field(self)
        self.edit_new_chars.setText(source)
        self.edit_new_chars.setFont(ui_font(12))
        self.edit_new_chars.setAccessibleName(caption)
        self.edit_new_chars.setPlaceholderText(_tr("输入新字符"))
        self.edit_new_chars.setClearButtonEnabled(True)
        form.addWidget(self.edit_new_chars, 1, 2)
        self.body.addLayout(form)

    def _build_grid(self, mode: str):
        card = QFrame(self)
        card.setObjectName("editorCard")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(16, 10, 16, 12)
        layout.setSpacing(9)
        self.body.addWidget(card, 1)

        toolbar = QHBoxLayout()
        toolbar.setSpacing(12)
        toolbar.addWidget(editor_label(_tr("逐字编辑"), "heading", 11, True))
        self._stats = editor_label("")
        toolbar.addWidget(self._stats)
        self._warning = editor_label(_tr("字数变化，原时间戳将丢失"), "warning")
        self._warning.hide()
        toolbar.addWidget(self._warning)
        toolbar.addStretch()
        self.btn_toggle_linked = TransparentPushButton(
            FluentIcon.CHECKBOX, _tr("全部连词"), self
        )
        self.btn_toggle_linked.setToolTip(
            _tr(
                "若全部未连词，则将除最后一个字符外的向后连词全部勾选；否则全部取消连词"
            )
        )
        self.btn_toggle_linked.setAutoDefault(False)
        self.btn_toggle_linked.clicked.connect(self._on_toggle_all_linked)
        toolbar.addWidget(self.btn_toggle_linked)
        layout.addLayout(toolbar)

        header = QWidget()
        self._ruby_header = editor_label(_tr("注音"))
        _columns(
            header,
            editor_label(_tr("字符")),
            self._ruby_header,
            editor_label(_tr("节奏点")),
            editor_label(_tr("向后连词")),
        )
        layout.addWidget(header)
        self._rows_scroll = ScrollArea(self)
        self._rows_scroll.setWidgetResizable(True)
        self._rows_scroll.enableTransparentBackground()
        self._rows_scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        self._rows_scroll.setMinimumHeight(35)
        self._rows_scroll.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._rows_container = QWidget()
        self._rows_layout = QVBoxLayout(self._rows_container)
        self._rows_layout.setContentsMargins(0, 0, 0, 0)
        self._rows_layout.setSpacing(8)
        self._rows_layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        self._rows_scroll.setWidget(self._rows_container)
        self._rows_container.setAutoFillBackground(False)
        layout.addWidget(self._rows_scroll, 1)
        self._empty = editor_label("")
        self._empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._empty.setMinimumHeight(35)
        layout.addWidget(self._empty, 1)
        self._header = header

        separator = QFrame()
        separator.setObjectName("separator")
        separator.setFixedHeight(1)
        layout.addWidget(separator)
        split = QHBoxLayout()
        split.setSpacing(14)
        split.addWidget(editor_label(_tr("注音分段"), "heading", 10, True))
        split.addStretch()
        self._radio_direct = RadioButton(_tr("手动分段"), card)
        self._radio_direct.setToolTip(_tr("用半角逗号分段，例如「ほ,し」"))
        self._radio_by_char = RadioButton(_tr("按字符均分"), card)
        self._radio_by_char.setToolTip(_tr("忽略逗号，将注音按字符分配到节奏点"))
        self._radio_by_mora = RadioButton(_tr("按音拍均分"), card)
        self._radio_by_mora.setToolTip(_tr("按 mora 均分（推荐）"))
        radios = (self._radio_direct, self._radio_by_char, self._radio_by_mora)
        radios[{"direct": 0, "char": 1}.get(mode, 2)].setChecked(True)
        for radio in radios:
            split.addWidget(radio)
            radio.toggled.connect(self._on_split_toggled)
        layout.addLayout(split)

    def eventFilter(self, watched, event):  # noqa: N802
        if event.type() == QEvent.Type.FocusIn:
            index = watched.property("characterIndex")
            if index is not None:
                self._preview.focus_cell(index)
                self._reveal_row(index)
        elif event.type() == QEvent.Type.FocusOut:
            self._preview.focus_cell(-1)
        return super().eventFilter(watched, event)

    def _reveal_row(self, index: int):
        # QScrollArea targets a line edit's caret instead of its full bounds.
        # Scroll the containing row so the bottom of the field stays visible.
        item = self._rows_layout.itemAt(index)
        if item is not None:
            self._rows_scroll.ensureWidgetVisible(item.widget(), 0, 1)

    def _focus_ruby(self, index: int):
        edit = self._char_rows[index][1]
        edit.setFocus()
        edit.selectAll()
        self._reveal_row(index)

    def _finish_setup(self, focus: LineEdit):
        """Fit a short selection snugly, cap long selections at six visible rows."""
        self.ensurePolished()
        self._fit_rows()
        focus.setFocus()
        focus.selectAll()

    def _fit_rows(self):
        # Grow as a pasted word adds rows, without overriding a manual resize.
        self.body.activate()
        visible_rows = min(6, max(1, len(self._char_rows)))
        height = self.minimumSizeHint().height()
        if visible_rows > 1:
            row_height = self._rows_layout.itemAt(0).sizeHint().height()
            height += (visible_rows - 1) * (row_height + self._rows_layout.spacing())
        if self._auto_height is None:
            fit_to_screen(
                self, max(620, self.minimumSizeHint().width()), height, margin=52
            )
        elif height > self.height():
            extra = available_rect(self).bottom() - self.frameGeometry().bottom()
            self.resize(self.width(), min(height, self.height() + max(0, extra)))
        self._auto_height = self.height()

    def _on_split_toggled(self, checked: bool):
        if checked:
            self._update_preview()

    def _append_char_row(self):
        row = QWidget(self._rows_container)
        glyph = editor_label("", "glyph", 14, True)
        ruby = _field(row)
        ruby.setFont(ui_font(11))
        ruby.setPlaceholderText(_tr("输入注音"))
        ruby.setToolTip(_tr("手动分段时，用半角逗号分隔注音"))
        count = _field(row)
        count.setValidator(QIntValidator(0, 2_147_483_647, count))
        count.setFont(ui_font(11))
        count.setToolTip(_tr("节奏点为非负整数"))
        link = CheckBox(row)
        # A textless Fluent checkbox still reserves space for a caption.
        compact = "CheckBox { min-width: 21px; max-width: 21px; spacing: 0; }"
        setCustomStyleSheet(link, compact, compact)
        link.setFixedSize(22, 24)
        link.setToolTip(
            _tr(
                "连接到下一字符（末字/行尾不可连词，提交时将跳过并提示；停顿点允许连词）"
            )
        )
        _columns(row, glyph, ruby, count, link)
        for edit in (ruby, count):
            edit.textChanged.connect(self._on_row_edited)
        link.toggled.connect(self._on_row_edited)
        self._rows_layout.addWidget(row)
        previous = self._char_rows[-1][3] if self._char_rows else self.edit_new_chars
        for field in (ruby, count, link):
            field.setProperty("characterIndex", len(self._char_rows))
            field.installEventFilter(self)
            QWidget.setTabOrder(previous, field)
            previous = field
        self._char_rows.append((glyph, ruby, count, link))

    def _on_row_edited(self):
        if not self._building_rows:
            self._draft_edited = True
            self._update_preview()

    def set_draft(self, text: str, values: list[tuple[str, str, bool]] | None):
        """Restore a mode switch or a dictionary entry in one layout pass."""
        with QSignalBlocker(self.edit_new_chars):
            self.edit_new_chars.setText(text)
        self._set_rows(split_graphemes(text), values)
        self._draft_edited = True

    def _rebuild_rows_on_text_change(self, text: str):
        self._draft_edited = True
        self._set_rows(split_graphemes(text))

    def _set_rows(self, glyphs, values=None):
        """Reuse controls by position when typing. Only explicit refills replace the draft."""
        auto_fit = self.isVisible() and self.height() == self._auto_height
        self._building_rows = True
        try:
            while len(self._char_rows) > len(glyphs):
                self._char_rows.pop()
                row = self._rows_layout.takeAt(len(self._char_rows)).widget()
                row.hide()
                row.deleteLater()
            for i, char in enumerate(glyphs):
                fresh = i == len(self._char_rows)
                if fresh:
                    self._append_char_row()
                label, ruby, count, link = self._char_rows[i]
                label.setText(char)
                label.setToolTip(Qt.convertFromPlainText(char))
                ruby.setAccessibleName(f"{char} · {_tr('注音')}")
                count.setAccessibleName(f"{char} · {_tr('节奏点')}")
                link.setAccessibleName(f"{char} · {_tr('向后连词')}")
                if fresh or (values is not None and i < len(values)):
                    reading, beats, linked = (
                        values[i]
                        if values is not None and i < len(values)
                        else ("", "1", False)
                    )
                    ruby.setText(reading)
                    count.setText(beats)
                    link.setChecked(linked)
        finally:
            self._building_rows = False
        self._update_preview()
        if auto_fit:
            self._fit_rows()

    def _fill_from_characters(self, chars):
        self._set_rows(
            [c.char for c in chars],
            [
                (
                    ",".join(p.text for p in c.ruby.parts) if c.ruby else "",
                    str(c.check_count),
                    c.linked_to_next,
                )
                for c in chars
            ],
        )

    def _on_toggle_all_linked(self):
        if len(self._char_rows) <= 1:
            return
        link_all = not any(row[3].isChecked() for row in self._char_rows)
        for i, (_, _, _, link) in enumerate(self._char_rows):
            with QSignalBlocker(link):
                link.setChecked(link_all and i < len(self._char_rows) - 1)
        self._on_row_edited()

    def _update_preview(self):
        mode = radio_split_mode(self._radio_direct, self._radio_by_char)
        self._ruby_header.setText(
            _tr("注音（用半角逗号分段）") if mode == "direct" else _tr("注音")
        )
        items = []
        total = 0
        for label, ruby, count, link in self._char_rows:
            try:
                beats = max(0, int(count.text()))
            except ValueError:
                beats = 1
            total += beats
            parts = split_ruby_segments(ruby.text(), beats, mode)
            items.append((label.text(), parts, link.isChecked()))
        self._empty.setVisible(not items)
        self._preview.set_items(items)
        self._stats.setText(
            _tr("{n} 字 · {beats} 个节奏点").format(n=len(items), beats=total)
        )
        self._header.setVisible(bool(items))
        self._rows_scroll.setVisible(bool(items))
        self.btn_toggle_linked.setEnabled(len(items) > 1)
        self.btn_toggle_linked.setVisible(len(items) > 1)
        linked = any(link for _, _, link in items)
        toggle_text = _tr("取消连词") if linked else _tr("全部连词")
        if self.btn_toggle_linked.text() != toggle_text:
            self.btn_toggle_linked.setText(toggle_text)
            self.btn_toggle_linked.setIcon(
                FluentIcon.CLEAR_SELECTION if linked else FluentIcon.CHECKBOX
            )
        self._update_actions()

    def _update_actions(self):
        valid = bool(self.edit_new_chars.text().strip())
        query = bool(self.edit_word.text().strip()) if self._bulk else valid
        applicable = not self._bulk or self._match_count > 0
        if not self._char_rows:
            self._empty.setText(
                _tr("输入搜索词后，可逐字设置注音和节奏点")
                if self._bulk and not query
                else _tr("输入新字符后，可逐字设置注音和节奏点")
            )
        self.btn_exec.setEnabled(valid and applicable)
        self.btn_query.setEnabled(query)
        mismatch = valid and applicable and len(self._char_rows) != self._source_count
        # Hide the previous caption first so both never stretch the window.
        if mismatch:
            self._stats.hide()
            self._warning.show()
        else:
            self._warning.hide()
            self._stats.setVisible(valid)
