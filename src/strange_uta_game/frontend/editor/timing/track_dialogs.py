"""导入工程与按行复制时间戳。只在确认时向调用方交付选择。"""

from __future__ import annotations

from PyQt6.QtWidgets import QHBoxLayout, QVBoxLayout, QWidget
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    CheckBox,
    ComboBox,
    PrimaryPushButton,
    PushButton,
    ScrollArea,
    StrongBodyLabel,
)

from strange_uta_game.backend.application.lyric_tracks import copy_line_times
from strange_uta_game.frontend.dialog_title_bar import AppDialog
from strange_uta_game.frontend.theme import theme


class _TrackDialog(AppDialog):
    def __init__(self, title, parent):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setMinimumWidth(390)
        self.setStyleSheet(f"QDialog {{background: {theme.bg_primary.name()};}}")
        self.panel = QVBoxLayout(self)
        self.panel.setContentsMargins(22, 18, 22, 18)
        self.panel.setSpacing(12)

    def add_buttons(self, text):
        footer = QHBoxLayout()
        footer.addStretch()
        cancel = PushButton(self.tr("取消"), self)
        cancel.clicked.connect(self.reject)
        footer.addWidget(cancel)
        self.confirm = PrimaryPushButton(text, self)
        self.confirm.clicked.connect(self.accept)
        self.confirm.setDefault(True)
        footer.addWidget(self.confirm)
        self.panel.addLayout(footer)


class ImportTracksDialog(_TrackDialog):
    def __init__(self, source, title, parent):
        super().__init__(self.tr("从 SUG 工程导入歌词轴"), parent)
        self.panel.addWidget(StrongBodyLabel(title))
        self.panel.addWidget(
            CaptionLabel(self.tr("仅导入所选歌词轴，保留当前工程的音频和歌曲信息。"))
        )
        scroll = ScrollArea(self)
        content = QWidget()
        rows = QVBoxLayout(content)
        rows.setContentsMargins(8, 8, 8, 8)
        self.checks = {}
        for track in source.tracks:
            check = CheckBox(
                self.tr("{name}    ·    {n} 行").format(
                    name=track.name, n=len(track.sentences)
                ),
                content,
            )
            check.setChecked(True)
            rows.addWidget(check)
            self.checks[track.id] = check
        scroll.setWidget(content)
        scroll.setWidgetResizable(True)
        scroll.setFixedHeight(min(300, 24 + 40 * len(source.tracks)))
        self.panel.addWidget(scroll)
        self.keep_groups = CheckBox(self.tr("保留演唱者分组"), self)
        self.keep_groups.setChecked(True)
        self.panel.addWidget(self.keep_groups)
        self.reuse = CheckBox(
            self.tr("同名演唱者的设置不同时，使用当前工程的设置"), self
        )
        self.panel.addWidget(self.reuse)
        self.add_buttons(self.tr("导入"))
        for check in self.checks.values():
            check.toggled.connect(
                lambda: self.confirm.setEnabled(bool(self.selected()))
            )

    def selected(self):
        return [tid for tid, check in self.checks.items() if check.isChecked()]


class CopyLineTimesDialog(_TrackDialog):
    def __init__(self, project, selection, parent, *, from_current=False):
        super().__init__(self.tr("跨轴复制行时间戳"), parent)
        self.project = project
        self.selection = selection
        self.panel.addWidget(StrongBodyLabel(self.tr("按行号对应，保留空行位置")))
        self.tracks = project.tracks
        line = QHBoxLayout()
        self.source = ComboBox(self)
        self.target = ComboBox(self)
        for combo in (self.source, self.target):
            combo.addItems([t.name for t in self.tracks])
            combo.setMinimumWidth(140)
        active = next(
            i for i, t in enumerate(self.tracks) if t.id == project.active_track_id
        )
        other = 0 if active else 1
        self.source.setCurrentIndex(active if from_current else other)
        self.target.setCurrentIndex(other if from_current else active)
        line.addWidget(self.source, 1)
        line.addWidget(BodyLabel(" → "))
        line.addWidget(self.target, 1)
        self.panel.addLayout(line)
        self.start = CheckBox(self.tr("行首时间戳"), self)
        self.end = CheckBox(self.tr("行尾时间戳"), self)
        opts = QHBoxLayout()
        for box in (self.start, self.end):
            box.setChecked(True)
            opts.addWidget(box)
        self.panel.addLayout(opts)
        self.mode = ComboBox(self)
        self.mode.addItems(
            [
                self.tr("仅填充缺失的时间戳"),
                self.tr("覆盖行首或行尾，保留逐字时间"),
                self.tr("清除匹配行的所有时间戳后复制"),
            ]
        )
        self.panel.addWidget(self.mode)
        self.only_selection = CheckBox(self.tr("仅处理选中行"), self)
        if selection:
            self.only_selection.setText(
                self.tr("仅第 {a} 至 {b} 行").format(
                    a=selection[0] + 1, b=selection[1] + 1
                )
            )
        else:
            self.only_selection.setEnabled(False)
        self.panel.addWidget(self.only_selection)
        self.summary = CaptionLabel(self)
        self.summary.setWordWrap(True)
        self.panel.addWidget(self.summary)
        self.add_buttons(self.tr("应用"))
        for combo in (self.source, self.target, self.mode):
            combo.currentIndexChanged.connect(self._update_summary)
        for box in (self.start, self.end, self.only_selection):
            box.toggled.connect(self._update_summary)
        self._update_summary()

    def _update_summary(self):
        self.source_track = self.tracks[self.source.currentIndex()]
        self.target_track = self.tracks[self.target.currentIndex()]
        self.confirm.setEnabled(False)
        if self.source_track is self.target_track:
            self.summary.setText(self.tr("请选择不同的来源轴和目标轴。"))
            return
        if not (self.start.isChecked() or self.end.isChecked()):
            self.summary.setText(self.tr("请至少选择一种时间戳。"))
            return
        first, last = self.selection if self.only_selection.isChecked() else (0, None)
        self.candidate = copy_line_times(
            self.source_track,
            self.target_track,
            first=first,
            last=last,
            start=self.start.isChecked(),
            end=self.end.isChecked(),
            mode=("missing", "overwrite", "clear")[self.mode.currentIndex()],
        )
        result = self.candidate
        text = self.tr("将修改 {n} 行，未配对 {u} 行。").format(
            n=result.changed, u=result.unmatched
        )
        if result.conflicts:
            text += self.tr("已跳过时间冲突行 {rows}。").format(
                rows=", ".join(map(str, result.conflicts[:12]))
            )
        self.summary.setText(text)
        self.confirm.setEnabled(result.changed > 0)
