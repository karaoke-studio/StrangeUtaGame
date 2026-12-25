"""在预览中的当前空行输入歌词。只有一行，写入编辑轴的普通 Sentence。"""

from __future__ import annotations

from PyQt6.QtCore import QEvent, Qt, QTextBoundaryFinder
from PyQt6.QtGui import QKeySequence
from PyQt6.QtWidgets import QApplication, QLineEdit

from strange_uta_game.backend.application.lyric_tracks import is_blank_row
from strange_uta_game.frontend.key_names import format_key_for_display
from strange_uta_game.frontend.theme import theme


class TrackLineInput(QLineEdit):
    def __init__(self, editor):
        super().__init__(editor.preview)
        self.editor = editor
        self.view = editor.preview
        self._target = None
        self._hint_font = self.font()
        self.textChanged.connect(self._update_font)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.setAccessibleName(self.tr("填写当前轴空行"))
        self.setMaxLength(1_000_000)
        self._theme()
        theme.changed.connect(self._theme)
        self.hide()
        self.view.installEventFilter(self)
        self.editingFinished.connect(self.commit)

    def _theme(self):
        self.setStyleSheet(f"""
            QLineEdit {{
                color: {theme.text_primary.name()}; background: transparent;
                border: none; padding: 0 6px;
            }}
            QLineEdit:hover {{ background: {theme.bg_hover.name()}; border-radius: 5px; }}
            QLineEdit:focus {{
                background: {theme.karaoke_bg.name()};
                border-bottom: 2px solid {theme.accent_warning.name()};
            }}
        """)

    def eventFilter(self, obj, event):
        if obj is self.view and event.type() in (QEvent.Type.Paint, QEvent.Type.Resize):
            self.sync()
        return super().eventFilter(obj, event)

    def _valid_target(self):
        if not self._target:
            return False
        project, tid, rows, _ = self._target
        return (
            project is self.editor._project
            and tid == project.active_track_id
            and rows is project.sentences
        )

    def has_draft(self):
        return bool(self.text()) and self._valid_target()

    def _update_font(self):
        # 输入中的正文与编辑轴同字号，只有空行提示使用界面字体。
        self.setFont(self.view._font_current if self.text() else self._hint_font)

    def sync(self):
        p = self.editor._project
        view = self.view
        if self._target and not self._valid_target():
            self._target = None
            self.setText("")
        if not p or len(p.tracks) < 2 or view._is_playing or p is not view._project:
            self.hide()
            return
        if self.hasFocus() and self._valid_target():
            index = self._target[3]
        else:
            index = min(
                max(0, round(view._scroll_target_line)),
                max(0, view._preview_rows() - 1),
            )
            if index < len(p.sentences) and not is_blank_row(p.sentences[index]):
                self.hide()
                return
            if not self._valid_target() or index != self._target[3]:
                self.setText("")
                self._target = (p, p.active_track_id, p.sentences, index)
                self.setPlaceholderText(
                    self.tr("点击输入第 {n} 行 · {paste} 粘贴").format(
                        n=index + 1, paste=format_key_for_display("Ctrl+V")
                    )
                )
        width = min(520, max(80, view.width() - 100))
        height = view.empty_edit_height()
        center = view.editing_row_center(index)
        if center < 0 or center > view.height():
            self.hide()
            return
        self.setGeometry(
            (view.width() - width) // 2, center - height // 2, width, height
        )
        if self.isHidden():
            self.show()
            self.editor.track_bar.raise_()

    def focusInEvent(self, event):
        self.view.finish_scroll()
        super().focusInEvent(event)

    def begin(self, index=None):
        if index is not None:
            self.view._scroll_to_line(index)
        else:
            self.view.finish_scroll()
        self.sync()
        if self.isHidden() or not self._valid_target():
            return False
        self.setFocus()
        return True

    def commit(self):
        if self.has_draft():
            self._write(self.text().splitlines(), advance=False)

    def _write(self, lines, *, advance, split=False):
        if not self._valid_target():
            return
        index = self._target[3]
        if not self.editor._write_track_rows(
            index, lines, advance=advance, split=split
        ):
            return
        self._target = None
        # setText 同时清掉上一行的局部撤销栈，避免 Ctrl+Z 把它重填到新行。
        self.setText("")
        if advance:
            self.begin(index + len(lines))
        elif self.hasFocus():
            self.editor.setFocus()

    def keyPressEvent(self, event):
        # 连续录入刚跳到下一空行时，撤销上一行的提交。已有草稿由输入框自身撤销。
        if (
            not self.text()
            and not self.isUndoAvailable()
            and not self.isRedoAvailable()
        ):
            if event.matches(QKeySequence.StandardKey.Undo):
                self.editor.setFocus()
                self.editor._on_undo()
                event.accept()
                return
            if event.matches(QKeySequence.StandardKey.Redo):
                self.editor.setFocus()
                self.editor._on_redo()
                event.accept()
                return
        if event.key() == Qt.Key.Key_Escape:
            self.setText("")
            self.editor.setFocus()
            event.accept()
            return
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            # Qt 使用 UTF-16 位置。不要将 emoji、组合音标等字素从中间截断。
            encoded = self.text().encode("utf-16-le")
            boundary = QTextBoundaryFinder(
                QTextBoundaryFinder.BoundaryType.Grapheme, self.text()
            )
            boundary.setPosition(self.cursorPosition())
            if not boundary.isAtBoundary():
                boundary.toNextBoundary()
            offset = boundary.position() * 2
            left = encoded[:offset].decode("utf-16-le")
            right = encoded[offset:].decode("utf-16-le")
            self._write(
                [left, right] if right else [left], advance=not right, split=bool(right)
            )
            event.accept()
            return
        if event.matches(QKeySequence.StandardKey.Paste):
            text = QApplication.clipboard().text()
            if "\n" in text or "\r" in text:
                self.insert(text)
                self._write(self.text().splitlines(), advance=False)
                event.accept()
                return
        super().keyPressEvent(event)
