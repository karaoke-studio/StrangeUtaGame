"""多轴工程的文件范围、组合方式和独立演唱者分组。"""

from __future__ import annotations

from PyQt6.QtCore import Qt, QSignalBlocker
from PyQt6.QtWidgets import QHBoxLayout, QVBoxLayout, QWidget
from qfluentwidgets import (
    Action,
    CaptionLabel,
    CheckBox,
    ComboBox,
    FluentIcon as FIF,
    LineEdit,
    RoundMenu,
    TransparentPushButton,
    TransparentToolButton,
)

from strange_uta_game.backend.application.lyric_tracks import auto_groups, copy_groups
from strange_uta_game.backend.application.track_output import output_sources
from strange_uta_game.frontend.fluent_widgets import message_question
from strange_uta_game.frontend.ui_motion import ActionButton


class TrackExportPanel(QWidget):
    def __init__(self, page):
        super().__init__(page)
        self.page = page
        self.reset()
        self.hide()
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(8)
        row = QHBoxLayout()
        for scope, label in (
            ("all", self.tr("全选")),
            ("active", self.tr("仅当前轴")),
            ("visible", self.tr("选择可见轴")),
        ):
            btn = TransparentPushButton(label, self)
            btn.clicked.connect(lambda checked=False, s=scope: self.select(s))
            row.addWidget(btn)
        row.addStretch()
        root.addLayout(row)
        self.rows = QVBoxLayout()
        root.addLayout(self.rows)
        self.auto = ActionButton(self.tr("按演唱者自动拆分"), self)
        self.auto.clicked.connect(self.split)
        self.auto.setToolTip(self.tr("分别为勾选轴中使用的每位演唱者建立独立分组"))
        root.addWidget(self.auto)
        self.mode = ComboBox(self)
        self.mode.currentIndexChanged.connect(self._mode_changed)
        root.addWidget(self.mode)
        self.separator = LineEdit(self)
        self.separator.setText(" / ")
        self.separator.setPlaceholderText(self.tr("同行分隔符"))
        self.separator.hide()
        root.addWidget(self.separator)
        self.summary = CaptionLabel(self)
        self.summary.setWordWrap(True)
        root.addWidget(self.summary)

    def reset(self):
        self.project = None
        self.checks = {}
        self.roles = {}
        self._modes = []
        self._mode = "separate"

    @property
    def ids(self):
        if not self.project:
            return None
        return [t.id for t in self.project.tracks if self.checks[t.id].isChecked()]

    def refresh(self, project):
        if self.project is not project:
            self.reset()
            self.project = project
        prior = {tid: check.isChecked() for tid, check in self.checks.items()}
        roles = {tid: combo.currentIndex() for tid, combo in self.roles.items()}
        self.checks = {}
        self.roles = {}
        while self.rows.count():
            row = self.rows.takeAt(0).widget()
            row.hide()
            row.deleteLater()
        for i, track in enumerate(project.tracks):
            row = QWidget(self)
            layout = QVBoxLayout(row)
            layout.setContentsMargins(0, 0, 0, 4)
            layout.setSpacing(2)
            header = QHBoxLayout()
            header.setSpacing(4)
            check = CheckBox(track.name.replace("&", "&&"), row)
            check.setChecked(prior.get(track.id, True))
            check.setToolTip(track.name)
            self.checks[track.id] = check
            check.toggled.connect(self._scope_changed)
            header.addWidget(check, 1)
            primary = track.id == project.primary_track_id
            star = TransparentPushButton("★" if primary else "☆", row)
            star.setFixedWidth(32)
            star.setToolTip(self.tr("主输出轴") if primary else self.tr("设为主输出轴"))
            star.clicked.connect(lambda _, tid=track.id: self.set_primary(tid))
            header.addWidget(star)
            group = TransparentPushButton(self.tr("分组…"), row)
            group.clicked.connect(lambda _, t=track: self.edit_groups(t))
            header.addWidget(group)
            more = TransparentToolButton(FIF.MORE, row)
            more.setToolTip(self.tr("分组快捷操作"))
            more.clicked.connect(lambda _, t=track, b=more: self._menu(t, b))
            header.addWidget(more)
            layout.addLayout(header)
            text = " · ".join(
                ("★ " if g.is_primary and primary else "") + g.name
                for g in track.axis_groups
            ) or self.tr("整轴")
            caption = CaptionLabel(
                self.tr("{n} 行   {groups}").format(
                    n=len(track.sentences), groups=text
                ),
                row,
            )
            caption.setTextFormat(Qt.TextFormat.PlainText)
            caption.setWordWrap(True)
            caption.setContentsMargins(27, 0, 0, 0)
            layout.addWidget(caption)
            role = ComboBox(row)
            role.addItems(
                [self.tr("主歌词"), self.tr("翻译"), self.tr("音译"), self.tr("和声")]
            )
            role.setCurrentIndex(
                roles.get(track.id, 0 if primary else min(3, max(i, 1)))
            )
            self.roles[track.id] = role
            layout.addWidget(role)
            self.rows.addWidget(row)
        self._scope_changed()

    def select(self, scope):
        for track in self.project.tracks:
            check = self.checks[track.id]
            with QSignalBlocker(check):
                check.setChecked(
                    scope == "all"
                    or (scope == "visible" and track.visible)
                    or (scope == "active" and track.id == self.project.active_track_id)
                )
        self._scope_changed()

    def _scope_changed(self):
        item = self.page.format_list.currentItem()
        name = item.data(Qt.ItemDataRole.UserRole) if item else ""
        tracks = [self.project.track_by_id(tid) for tid in self.ids]
        self.auto.setEnabled(bool(tracks))
        modes = {"separate": self.tr("每轴独立文件（按分组拆分）")}
        self._grouped = any(t.axis_groups for t in tracks)
        if len(tracks) > 1 and not self._grouped:
            modes["time"] = self.tr("合并为一个文件 · 按时间排序")
            if name == "LRC (逐行)":
                modes.update(
                    same_time=self.tr("按行号组合 · 同一时间多行"),
                    joined=self.tr("按行号组合 · 同行拼接"),
                )
            elif name == "TXT":
                modes["interleave"] = self.tr("按行号交替排列")
            elif name == "SRT":
                modes["multiline"] = self.tr("按行号组合 · 同一字幕块多行")
            elif name == "TTML":
                modes["ttml"] = self.tr("按行号组合 · 指定 TTML 角色")
            elif name == "ASS":
                modes["layers"] = self.tr("每轴独立样式和图层")
        self._modes = list(modes)
        with QSignalBlocker(self.mode):
            self.mode.clear()
            self.mode.addItems(list(modes.values()))
            self.mode.setCurrentIndex(
                self._modes.index(self._mode) if self._mode in modes else 0
            )
            self.mode.setEnabled(len(modes) > 1)
        self._mode_changed()
        self.page._update_auto_pagination_availability()

    def _mode_changed(self):
        if not self._modes or self.mode.currentIndex() < 0:
            return
        self._mode = self._modes[self.mode.currentIndex()]
        ids = self.ids
        self.separator.setVisible(self._mode == "joined")
        for tid, combo in self.roles.items():
            combo.setVisible(self._mode == "ttml" and tid in ids)
        count = (
            len(output_sources(self.project, ids)) if self._mode == "separate" else 1
        )
        text = self.tr("已选 {n} 条轴，输出 {files} 个文件。").format(
            n=len(ids), files=count
        )
        if self._grouped and len(ids) > 1:
            text += self.tr("组合导出适用于未拆分的轴。")
        if self._mode in ("joined", "multiline", "same_time"):
            primary = next(
                (
                    t
                    for t in self.project.tracks
                    if t.id == self.project.primary_track_id and t.id in ids
                ),
                self.project.track_by_id(ids[0]),
            )
            text += self.tr("以「{name}」的行时间为准。").format(name=primary.name)
        self.summary.setText(text)
        self.page._update_settings_geometry()

    def combination(self):
        if self._mode == "separate":
            return None
        role_keys = ["main", "x-translation", "x-roman", "x-bg"]
        return dict(
            track_ids=self.ids,
            mode=self._mode,
            separator=self.separator.text(),
            roles={tid: role_keys[self.roles[tid].currentIndex()] for tid in self.ids},
        )

    def set_primary(self, tid):
        if tid != self.project.primary_track_id:
            self.page._commit_groups({}, tid)

    def edit_groups(self, track):
        groups = self.page._open_axis_group_dialog(track)
        if groups is not None:
            self.page._commit_groups({track.id: groups})

    def _confirm(self, ids):
        affected = [
            t.name for t in self.project.tracks if t.id in ids and t.axis_groups
        ]
        return not affected or message_question(
            self,
            self.tr("替换演唱者分组"),
            self.tr("将替换以下轴的分组设置，歌词保留。\n{names}").format(
                names="、".join(affected)
            ),
            yes_text=self.tr("替换"),
            no_text=self.tr("取消"),
            default_cancel=True,
        )

    def split(self):
        ids = self.ids
        if ids and self._confirm(ids):
            self.page._commit_groups(
                {
                    tid: auto_groups(self.project, self.project.track_by_id(tid))
                    for tid in ids
                }
            )

    def copy_to_checked(self, source):
        ids = [tid for tid in self.ids if tid != source.id]
        if ids and self._confirm(ids):
            self.page._commit_groups(
                {tid: copy_groups(source.axis_groups) for tid in ids}
            )

    def _menu(self, track, button):
        menu = RoundMenu(parent=self)

        def clear():
            if self._confirm([track.id]):
                self.page._commit_groups({track.id: []})

        apply = Action(
            FIF.COPY,
            self.tr("应用分组到其他勾选轴"),
            menu,
            triggered=lambda: self.copy_to_checked(track),
        )
        apply.setEnabled(
            bool(track.axis_groups) and any(tid != track.id for tid in self.ids)
        )
        menu.addAction(apply)
        remove = Action(FIF.DELETE, self.tr("清除此轴分组"), menu, triggered=clear)
        remove.setEnabled(bool(track.axis_groups))
        menu.addAction(remove)
        menu.exec(button.mapToGlobal(button.rect().bottomLeft()))
