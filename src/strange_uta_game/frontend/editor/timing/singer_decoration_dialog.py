"""插入演唱者装饰文本。每次执行由编辑器独立写入撤销栈。"""

from __future__ import annotations

from PyQt6.QtCore import QByteArray, QSignalBlocker, QSize, Qt, pyqtSignal
from PyQt6.QtGui import QIcon
from PyQt6.QtWidgets import (
    QApplication,
    QGridLayout,
    QHBoxLayout,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    ComboBox,
    LineEdit,
    StrongBodyLabel,
    SwitchButton,
)

from strange_uta_game.backend.application.singer_decoration import (
    SingerDecoration,
    singer_spans,
)
from strange_uta_game.backend.domain import Project
from strange_uta_game.frontend.dialog_title_bar import AppDialog
from strange_uta_game.frontend.settings.app_settings import AppSettings
from strange_uta_game.frontend.theme import theme
from strange_uta_game.frontend.ui_motion import ActionButton, PrimaryActionButton

from .dialogs import _make_singer_color_pixmap


class SingerDecorationDialog(AppDialog):
    execute_requested = pyqtSignal(object)

    def __init__(
        self, project: Project, parent: QWidget | None = None, *, singer_id: str = ""
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(self.tr("插入演唱者装饰文本"))
        self.setStyleSheet(f"QDialog {{background: {theme.bg_primary.name()};}}")
        self.setMinimumWidth(550)
        self.project = project
        self._settings = AppSettings()
        self._sample = ""
        self.options: SingerDecoration | None = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 20, 22, 18)
        layout.setSpacing(14)

        header = QHBoxLayout()
        header.setSpacing(12)
        header.addWidget(StrongBodyLabel(self.tr("演唱者"), self))
        self.singer = ComboBox(self)
        self.singer.setAccessibleName(self.tr("演唱者"))
        self.singer.setIconSize(QSize(20, 12))
        self.singer.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        header.addWidget(self.singer, 1)
        self.summary = CaptionLabel(self)
        header.addWidget(self.summary)
        layout.addLayout(header)

        fields = QGridLayout()
        fields.setHorizontalSpacing(12)
        fields.setVerticalSpacing(10)
        fields.setColumnStretch(1, 1)
        layout.addLayout(fields)
        defaults = SingerDecoration(singer_id)
        self.use_prefix, self.prefix, self.advance = self._add_side(
            fields, 0, self.tr("前装饰符号"), defaults.prefix, self.tr("提前时间 (ms)")
        )
        self.use_suffix, self.suffix, self.delay = self._add_side(
            fields, 1, self.tr("后装饰符号"), defaults.suffix, self.tr("延后时间 (ms)")
        )
        self.hint = CaptionLabel(self)
        self.hint.setWordWrap(True)
        layout.addWidget(self.hint)

        preview_row = QHBoxLayout()
        self.preview_label = CaptionLabel(self.tr("预览"), self)
        preview_row.addWidget(self.preview_label)
        self.preview = StrongBodyLabel(self)
        self.preview.setTextFormat(Qt.TextFormat.PlainText)
        self.preview.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        preview_row.addWidget(self.preview, 1)
        layout.addLayout(preview_row)
        layout.addStretch()

        buttons = QHBoxLayout()
        buttons.addStretch()
        self.execute_button = PrimaryActionButton(self.tr("执行"), self)
        self.execute_button.setDefault(True)
        self.execute_button.clicked.connect(self._execute)
        self.cancel_button = ActionButton(self.tr("取消"), self)
        self.cancel_button.clicked.connect(self.reject)
        for button in (self.execute_button, self.cancel_button):
            button.setMinimumWidth(88)
            buttons.addWidget(button)
        layout.addLayout(buttons)
        self.singer.currentIndexChanged.connect(self.refresh_matches)
        self._restore_state(singer_id)
        # 从主窗口直接退出时，仍打开的非模态对话框不会收到 done()。
        app = QApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(self._save_state)

    def _restore_state(self, fallback_id: str) -> None:
        saved = self._settings.get("singer_decoration", {})
        if not isinstance(saved, dict):
            saved = {}
        geometry = saved.get("window_geometry")
        if isinstance(geometry, str) and geometry:
            self.restoreGeometry(QByteArray.fromHex(geometry.encode()))
        for key, field in (
            ("prefix", self.prefix),
            ("suffix", self.suffix),
            ("advance_ms", self.advance),
            ("delay_ms", self.delay),
        ):
            value = saved.get(key)
            if isinstance(value, str):
                field.setText(value)
        self.use_prefix.setChecked(saved.get("use_prefix") is not False)
        self.use_suffix.setChecked(saved.get("use_suffix") is not False)

        # 同一工程按 ID 匹配。跨工程只在同名演唱者唯一时复用选择。
        singer_id = saved.get("singer_id", "")
        if not self.project.get_singer(singer_id):
            name = saved.get("singer_name")
            matches = [s.id for s in self.project.singers if name and s.name == name]
            singer_id = matches[0] if len(matches) == 1 else fallback_id
        self.refresh_singers(singer_id)

    def _save_state(self) -> None:
        singer = self.project.get_singer(self.singer.currentData())
        # 保存输入框原文，保留关闭一侧的输入，以及留空与 0 的区别。
        state = {
            "singer_id": singer.id if singer else "",
            "singer_name": singer.name if singer else "",
            "use_prefix": self.use_prefix.isChecked(),
            "use_suffix": self.use_suffix.isChecked(),
            "prefix": self.prefix.text(),
            "suffix": self.suffix.text(),
            "advance_ms": self.advance.text(),
            "delay_ms": self.delay.text(),
            "window_geometry": bytes(self.saveGeometry().toHex()).decode("ascii"),
        }
        if state != self._settings.get("singer_decoration"):
            self._settings.set("singer_decoration", state)
            self._settings.save()

    def done(self, result: int) -> None:
        self._save_state()
        super().done(result)

    def _execute(self) -> None:
        if self.options is not None:
            self._save_state()
            self.execute_requested.emit(self.options)

    def _add_side(
        self, grid: QGridLayout, row: int, label: str, default: str, time_label: str
    ) -> tuple[SwitchButton, LineEdit, LineEdit]:
        switch = SwitchButton(self)
        switch.setOnText(label)
        switch.setOffText(label)
        switch.setChecked(True)
        symbol = LineEdit(self)
        symbol.setAccessibleName(label)
        symbol.setPlaceholderText(self.tr("请输入符号"))
        symbol.setText(default)
        time = LineEdit(self)
        time.setAccessibleName(time_label)
        time.setPlaceholderText(self.tr("留空仅插文字"))
        time.setFixedWidth(
            max(116, time.fontMetrics().horizontalAdvance(time.placeholderText()) + 32)
        )
        time.setInputMethodHints(Qt.InputMethodHint.ImhDigitsOnly)
        grid.addWidget(switch, row, 0)
        for column, widget in enumerate((symbol, BodyLabel(time_label, self), time), 1):
            grid.addWidget(widget, row, column)
            switch.checkedChanged.connect(widget.setEnabled)
        switch.checkedChanged.connect(self._refresh)
        symbol.textChanged.connect(self._refresh)
        time.textChanged.connect(self._refresh)
        return switch, symbol, time

    def refresh_singers(self, singer_id: str = "") -> None:
        singer_id = singer_id or self.singer.currentData()
        with QSignalBlocker(self.singer):
            self.singer.clear()
            for item in self.project.singers:
                name = self.tr("未命名") if item.name == "未命名" else item.name
                icon = QIcon(_make_singer_color_pixmap(item.get_all_colors(), 20, 12))
                self.singer.addItem(name, icon, userData=item.id)
            self.singer.setCurrentIndex(max(0, self.singer.findData(singer_id)))
        self.refresh_matches()

    def refresh_matches(self) -> None:
        # 执行、撤销和重做都可能用快照替换整份歌词。
        self.sentences = self.project.sentences
        self.singer.setIcon(self.singer.itemIcon(self.singer.currentIndex()))
        singer_id = self.singer.currentData()
        self._sample = ""
        count = 0
        for sentence in self.sentences:
            for start, end in singer_spans(sentence, singer_id):
                if not count:
                    self._sample = "".join(
                        ch.char for ch in sentence.characters[start:end]
                    )
                count += 1
        self.summary.setText(self.tr("当前歌词轴共 {n} 段").format(n=count))
        self._refresh()

    def show_result(self, count: int) -> None:
        self.hint.setText(self.tr("已为 {n} 段歌词添加装饰。").format(n=count))
        self.preview_label.setText(self.tr("执行结果"))
        self._show_sample(self._sample)

    def _refresh(self) -> None:
        left = self.use_prefix.isChecked()
        right = self.use_suffix.isChecked()
        prefix = self.prefix.text() if left else ""
        suffix = self.suffix.text() if right else ""
        advance = self.advance.text().strip() if left else ""
        delay = self.delay.text().strip() if right else ""
        self.options = None
        if not self._sample:
            hint = self.tr("当前歌词轴没有这位演唱者的歌词。")
        elif not left and not right:
            hint = self.tr("请至少开启一侧装饰。")
        elif left and not prefix.strip():
            hint = self.tr("请填写前装饰符号。")
        elif right and not suffix.strip():
            hint = self.tr("请填写后装饰符号。")
        elif any(t and (not t.isdecimal() or len(t) > 9) for t in (advance, delay)):
            hint = self.tr("时间请填写不超过 9 位的非负整数，单位为毫秒。")
        else:
            hint = self.tr("时间留空时只插入文字。填 0 时沿用原时间。")
            self.options = SingerDecoration(
                singer_id=self.singer.currentData(),
                prefix=prefix,
                suffix=suffix,
                advance_ms=int(advance) if advance else None,
                delay_ms=int(delay) if delay else None,
            )
        self.hint.setText(hint)
        self.execute_button.setEnabled(self.options is not None)
        self.preview_label.setText(self.tr("预览"))
        self._show_sample(prefix + self._sample + suffix if self._sample else "—")

    def _show_sample(self, sample: str) -> None:
        self.preview.setText(
            self.preview.fontMetrics().elidedText(
                sample, Qt.TextElideMode.ElideMiddle, self.minimumWidth() - 130
            )
        )
