"""歌词预览左上角的浮动轴标签。选中、可见、导出主轴互相独立。"""

from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path

from PyQt6.QtCore import QEvent, QPointF, QRectF, QSignalBlocker, QSize, Qt, QTimer
from PyQt6.QtGui import QColor, QPainter, QPainterPath, QPen
from PyQt6.QtWidgets import (
    QAbstractButton,
    QApplication,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLineEdit,
    QSizePolicy,
    QTabBar,
)
from qfluentwidgets import (
    Action,
    FluentIcon as FIF,
    RoundMenu,
    TransparentToolButton,
    qconfig,
    themeColor,
)

from strange_uta_game.backend.application.commands.sentence_snapshot import (
    SentenceSnapshotCommand,
)
from strange_uta_game.backend.application.commands.tracks import TrackLayoutCommand
from strange_uta_game.backend.application.lyric_tracks import (
    derive_track,
    import_tracks,
    unique_name,
)
from strange_uta_game.backend.domain import LyricTrack
from strange_uta_game.backend.infrastructure.parsers.romaji import RomajiOptions
from strange_uta_game.backend.infrastructure.persistence.sug_io import (
    SugMigrator,
    SugProjectParser,
)
from strange_uta_game.frontend.appearance import relative_luminance
from strange_uta_game.frontend.fluent_widgets import message_question
from strange_uta_game.frontend.settings.app_settings import AppSettings
from strange_uta_game.frontend.theme import theme
from strange_uta_game.frontend.workers import ProjectLoadWorker
from . import task_runner
from .track_dialogs import CopyLineTimesDialog, ImportTracksDialog


_OVERLAY_HEIGHT = 32
_CONTROL_HEIGHT = _OVERLAY_HEIGHT - 4  # 外框和内边距各 1px


class _Eye(QAbstractButton):
    def __init__(self, parent):
        super().__init__(parent)
        self.setFixedSize(30, 24)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setCheckable(True)
        self.setToolTip(self.tr("显示或隐藏此轴，Alt + 单击独显或还原"))

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.translate(12, 2)
        painter.scale(0.8, 0.85)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        color = (
            themeColor()
            if self.underMouse()
            else (theme.text_primary if self.isChecked() else theme.text_secondary)
        )
        painter.setPen(QPen(color, 1.5))
        path = QPainterPath(QPointF(2, 12))
        path.cubicTo(7, 4, 15, 4, 20, 12)
        path.cubicTo(15, 20, 7, 20, 2, 12)
        painter.drawPath(path)
        painter.drawEllipse(QPointF(11, 12), 2.8, 2.8)
        if not self.isChecked():
            painter.drawLine(4, 4, 18, 20)
        painter.end()


class _SingerLabelsButton(QAbstractButton):
    """分轴栏最前面的开关：主题色表示显示，压暗一档表示隐藏。"""

    def __init__(self, parent):
        super().__init__(parent)
        self.setCheckable(True)
        self.setFixedHeight(_OVERLAY_HEIGHT)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.retranslate()
        theme.changed.connect(self.update)
        qconfig.themeColorChanged.connect(self.update)

    def retranslate(self):
        self.setText(self.tr("演唱者显示"))
        self.setToolTip(self.tr("切换当前歌词轴的演唱者标签显示"))
        self.updateGeometry()

    def changeEvent(self, event):
        if event.type() == QEvent.Type.LanguageChange:
            self.retranslate()
        super().changeEvent(event)

    def sizeHint(self):
        return QSize(self.fontMetrics().horizontalAdvance(self.text()) + 20, self.height())

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        accent = QColor(themeColor())
        if self.isEnabled():
            color = accent if self.isChecked() else accent.darker(155)
            if self.isDown():
                color = color.darker(112)
            elif self.underMouse():
                color = color.lighter(108)
            foreground = (
                QColor("#000000")
                if relative_luminance(color) > 0.18
                else QColor("#FFFFFF")
            )
        else:
            color = theme.border_primary
            foreground = theme.text_disabled
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(color)
        painter.drawRoundedRect(QRectF(self.rect()), 8, 8)
        painter.setPen(foreground)
        painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, self.text())
        painter.end()


class TrackBar(QFrame):
    def __init__(self, editor):
        super().__init__(editor.preview)
        self.editor = editor
        self.setObjectName("lyricTrackOverlay")
        self._solo = None
        self._rename_id = None
        self._shown_project = None
        self._shown_id = None
        self._import_task = None
        self.tabs = QTabBar(self)
        # 浮层可能先以空标签栏参与一次布局，部分 Qt 样式会缓存高度 0。
        self.tabs.setFixedHeight(_CONTROL_HEIGHT)
        self.tabs.setMovable(True)
        self.tabs.setDrawBase(False)
        self.tabs.setExpanding(False)
        self.tabs.setElideMode(Qt.TextElideMode.ElideRight)
        self.tabs.setUsesScrollButtons(True)
        self.tabs.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        # 滚轮、点击和 Qt 自身的切换都必须指向同一条编辑轴。
        self.tabs.currentChanged.connect(self._changed)
        self.tabs.tabBarDoubleClicked.connect(self.rename)
        self.tabs.tabMoved.connect(self._moved)
        self.tabs.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tabs.customContextMenuRequested.connect(self._context)
        self.add = TransparentToolButton(FIF.ADD, self)
        self.add.setFixedSize(_CONTROL_HEIGHT, _CONTROL_HEIGHT)
        self.add.setIconSize(QSize(13, 13))
        self.add.setToolTip(self.tr("添加歌词轴"))
        self.add.setAccessibleName(self.tr("添加歌词轴"))
        self.add.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.add.clicked.connect(self._new_menu)
        self.singer_labels_button = _SingerLabelsButton(editor.preview)
        self.singer_labels_button.hide()
        self.singer_labels_button.clicked.connect(self._toggle_singer_labels)
        self.delete_button = TransparentToolButton(FIF.DELETE, self)
        self.delete_button.setFixedSize(_CONTROL_HEIGHT, _CONTROL_HEIGHT)
        self.delete_button.setIconSize(QSize(14, 14))
        self.delete_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.delete_button.setAccessibleName(self.tr("删除当前轴"))
        self.delete_button.clicked.connect(self._delete_current)
        self.delete_button.hide()
        self.edit = QLineEdit(self.tabs)
        self.edit.setFixedHeight(_CONTROL_HEIGHT)
        self.edit.hide()
        self.edit.installEventFilter(self)
        self.edit.editingFinished.connect(self._finish_name)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(1, 1, 1, 1)
        layout.setSpacing(1)
        layout.addWidget(self.tabs, 1)
        layout.addWidget(self.add)
        layout.addWidget(self.delete_button)
        self.setFixedHeight(_OVERLAY_HEIGHT)
        self._theme()
        theme.changed.connect(self._theme)
        qconfig.themeColorChanged.connect(self._theme)
        editor.preview.installEventFilter(self)
        self.hide()

    def _place(self):
        width = self.editor.preview.width()
        button = self.singer_labels_button
        button.resize(button.sizeHint())
        button.move(8, 7)
        x = button.geometry().right() + 7
        y = button.y()
        # 窄窗口给轴标签和增删按钮留出空间。
        if width - x - 28 < 164:
            x, y = 8, button.geometry().bottom() + 7
        limit = max(80, min(390, width - x - 28, max(164, round(width * 0.55))))
        actions = 1 if self.delete_button.isHidden() else 2
        wanted = (
            self.tabs.sizeHint().width() + 4
            + actions * (_CONTROL_HEIGHT + self.layout().spacing())
        )
        self.setGeometry(x, y, min(limit, wanted), _OVERLAY_HEIGHT)
        self.editor.preview._overlay_bottom = self.geometry().bottom() + 5
        button.raise_()
        self.raise_()

    def _theme(self):
        bg = theme.karaoke_bg
        accent = QColor(themeColor())
        self.edit.setStyleSheet(f"""
            QLineEdit {{
                background: {bg.name()}; color: {theme.text_primary.name()};
                border: 1px solid {accent.name()}; border-radius: 5px;
                padding: 0 5px;
            }}
        """)
        self.setStyleSheet(f"""
            QFrame#lyricTrackOverlay {{
                background-color: rgba({bg.red()}, {bg.green()}, {bg.blue()}, 238);
                border: 1px solid {theme.border_primary.name()}; border-radius: 8px;
            }}
        """)
        self.tabs.setStyleSheet(f"""
            QTabBar::tab {{
                padding: 0 12px 0 0; height: {_CONTROL_HEIGHT - 2}px;
                min-width: 68px; max-width: 135px;
                border-bottom: 2px solid transparent; color: {theme.text_primary.name()};
            }}
            QTabBar::tab:hover {{ background: {theme.bg_hover.name()}; border-radius: 5px; }}
            QTabBar::tab:selected {{
                background-color: rgba({accent.red()}, {accent.green()}, {accent.blue()}, 44);
                border-radius: 5px; border-bottom: 2px solid {accent.name()}; font-weight: 700;
            }}
            QTabBar QToolButton {{
                background-color: {bg.name()}; border: none; border-radius: 3px;
            }}
            QTabBar QToolButton:hover {{ background-color: {theme.bg_hover.name()}; }}
        """)

    @property
    def project(self):
        return self.editor._project

    def refresh(self):
        p = self.project
        self.setVisible(p is not None)
        self.singer_labels_button.setVisible(p is not None)
        if not p:
            self._shown_project = self._shown_id = self._solo = None
            self._cancel_name()
            self.singer_labels_button.setEnabled(False)
            self.singer_labels_button.setChecked(False)
            return
        if p is not self._shown_project:
            self._solo = None
            self._cancel_name()
        self._shown_project = p
        self._shown_id = p.active_track_id
        with QSignalBlocker(self.tabs):
            ids = [self.tabs.tabData(i) for i in range(self.tabs.count())]
            if ids != [t.id for t in p.tracks]:
                self._solo = None
                self._cancel_name()
                while self.tabs.count():
                    button = self.tabs.tabButton(0, QTabBar.ButtonPosition.LeftSide)
                    self.tabs.removeTab(0)
                    if button:
                        button.deleteLater()
                for t in p.tracks:
                    i = self.tabs.addTab("")
                    self.tabs.setTabData(i, t.id)
                    eye = _Eye(self.tabs)
                    eye.clicked.connect(lambda checked, tid=t.id: self._eye(tid))
                    self.tabs.setTabButton(i, QTabBar.ButtonPosition.LeftSide, eye)
            for i, track in enumerate(p.tracks):
                name = track.name.replace("&", "&&")
                self.tabs.setTabText(i, name)
                self.tabs.setTabToolTip(
                    i, self.tr("{name} · 双击改名，拖动排序").format(name=track.name)
                )
                eye = self.tabs.tabButton(i, QTabBar.ButtonPosition.LeftSide)
                eye.setChecked(track.visible)
                eye.setAccessibleName(self.tr("显示 {name}").format(name=track.name))
                if track.id == p.active_track_id:
                    self.tabs.setCurrentIndex(i)
        self.editor.toolbar.copy_track_times_action.setEnabled(len(p.tracks) > 1)
        self.singer_labels_button.setEnabled(True)
        self.singer_labels_button.setChecked(
            self.editor.preview.singer_labels_visible_for(p.active_track)
        )
        self.delete_button.setVisible(len(p.tracks) > 1)
        self.delete_button.setToolTip(
            self.tr("删除「{name}」").format(name=p.active_track.name)
        )
        self._place()

    def refresh_singer_labels_button(self):
        """软件默认值变化后，同步未单独选择过的轴的按钮状态。"""
        p = self.project
        if p is not None:
            self.singer_labels_button.setChecked(
                self.editor.preview.singer_labels_visible_for(p.active_track)
            )

    def changeEvent(self, event):
        if event.type() == QEvent.Type.LanguageChange and hasattr(
            self, "singer_labels_button"
        ):
            self.singer_labels_button.retranslate()
            self._place()
        super().changeEvent(event)

    def _busy(self):
        if not self.project or self.editor._reject_during_ruby_analysis():
            return True
        if getattr(self.editor._file_loader, "_lyric_thread", None) is not None:
            self.editor._show_runtime_error(self.tr("歌词正在解析，请稍后再切换轴"))
            return True
        self.editor.track_input.commit()
        return False

    def save_cursor(self):
        p, preview = self.project, self.editor.preview
        if p and p.active_track_id == self._shown_id:
            p.active_track.cursor = p.get_selected_checkpoint() or (
                max(0, preview._current_line_idx),
                max(0, preview._current_char_idx),
                0,
            )

    def _changed(self, idx):
        if idx >= 0:
            self.select(self.tabs.tabData(idx))

    def select(self, tid, row=None, char=None) -> bool:
        if self._busy():
            QTimer.singleShot(0, self.refresh)
            return False
        if tid == self.project.active_track_id and row is None:
            return True
        self.save_cursor()
        self._solo = None
        self.project.select_track(tid)
        if row is not None:
            self.project.active_track.cursor = (row, char, 0)
        self.editor._refresh_track_view(follow=row is None, clicked=row is not None)
        return True

    def _eye(self, tid):
        self.toggle(
            tid,
            bool(QApplication.keyboardModifiers() & Qt.KeyboardModifier.AltModifier),
        )

    def _toggle_singer_labels(self, checked=False):
        p = self.project
        if p is None:
            return
        p.active_track.show_singer_labels = bool(checked)
        preview = self.editor.preview
        preview.refresh_singer_labels()
        self.singer_labels_button.setChecked(
            preview.singer_labels_visible_for(p.active_track)
        )
        store = getattr(self.editor, "_store", None)
        if store is not None:
            store.notify("tracks")

    def toggle(self, tid, solo=False):
        if self._busy():
            self.refresh()
            return
        p = self.project
        self.save_cursor()
        current = p.active_track_id
        visible = {t.id for t in p.tracks if t.visible}
        if solo:
            if self._solo and self._solo[0] == tid:
                _, visible, current = self._solo
                self._solo = None
            else:
                self._solo = (tid, visible, current)
                visible, current = {tid}, tid
        else:
            self._solo = None
            visible.symmetric_difference_update([tid])
            if not visible:
                self.refresh()
                return
            if current not in visible:
                current = next(t.id for t in p.tracks if t.id in visible)
        for t in p.tracks:
            t.visible = t.id in visible
        p.select_track(current)
        if current == self._shown_id:
            self.refresh()
            self.editor.preview.refresh_reference_tracks()
        else:
            self.editor._refresh_track_view(follow=True)

    def _run(self, command):
        timing = self.editor._timing_service
        if timing and timing.command_manager:
            timing.command_manager.execute(command)
        else:
            command.execute()
            if self.editor._store:
                self.editor._store.mark_dirty()
        self._solo = None
        if (
            isinstance(command, TrackLayoutCommand)
            and self.project.active_track_id == self._shown_id
        ):
            self.refresh()
            if not command.new_names:
                self.editor.preview.refresh_reference_tracks()
            if self.editor._store:
                self.editor._store.data_changed.emit("tracks")
            self.editor.setFocus()
        else:
            self.editor._refresh_track_view(follow=False)
        if self.editor._store and getattr(command, "added_singers", None):
            self.editor._store.notify("singers")

    def _moved(self, old, new):
        if self._busy():
            QTimer.singleShot(0, self.refresh)
            return
        ordered = list(self.project.tracks)
        ordered.insert(new, ordered.pop(old))
        self.save_cursor()
        self._run(
            TrackLayoutCommand(self.project, self.tr("调整歌词轴顺序"), tracks=ordered)
        )

    def rename(self, idx):
        if idx < 0 or self._busy():
            return
        self._rename_id = self.tabs.tabData(idx)
        self.edit.setText(self.project.track_by_id(self._rename_id).name)
        self.resize(
            min(max(self.width(), 182), self.editor.preview.width() - 18), self.height()
        )
        self.layout().activate()
        rect = self.tabs.tabRect(idx)
        self.edit.setGeometry(
            max(0, min(rect.left(), self.tabs.width() - 130)),
            0,
            min(self.tabs.width(), max(rect.width(), 130)),
            self.tabs.height(),
        )
        self.edit.show()
        self.edit.raise_()
        self.edit.setFocus()
        self.edit.selectAll()

    def _cancel_name(self):
        self._rename_id = None
        self.edit.hide()
        self._place()

    def eventFilter(self, obj, event):
        if obj is self.editor.preview and event.type() == QEvent.Type.Resize:
            self._place()
        if obj is self.edit and event.type() == QEvent.Type.KeyPress:
            if event.key() == Qt.Key.Key_Escape:
                self._cancel_name()
                return True
            if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                # 提交会隐藏输入框并转移焦点，先拦截回车，避免冒泡到歌词区断行。
                event.accept()
                self._finish_name()
                return True
        return super().eventFilter(obj, event)

    def commit_name(self):
        if self._rename_id:
            self._finish_name()

    def _finish_name(self):
        tid, name = self._rename_id, self.edit.text().strip()
        self._cancel_name()
        if (
            tid
            and name
            and self.project is self._shown_project
            and name != self.project.track_by_id(tid).name
        ):
            name = unique_name(
                name, (t.name for t in self.project.tracks if t.id != tid)
            )
            self._run(
                TrackLayoutCommand(
                    self.project, self.tr("重命名歌词轴"), names={tid: name}
                )
            )

    def install_tracks(self, tracks, singers=None, *, replace=False):
        """把一批准备好的轴和新增演唱者作为一个可撤销操作装入工程。"""
        if not tracks:
            return
        self.save_cursor()
        p = self.project
        self._run(
            TrackLayoutCommand(
                p,
                self.tr("替换歌词轴") if replace else self.tr("添加歌词轴"),
                tracks=tracks if replace else [*p.tracks, *tracks],
                active_id=tracks[0].id,
                singers=singers,
            )
        )

    def _name(self, base):
        return unique_name(base, (t.name for t in self.project.tracks))

    def create(self, kind, source_id=None):
        if self._busy():
            return
        self.save_cursor()
        p = self.project
        source = p.track_by_id(source_id or p.active_track_id)
        base = {
            "copy": self.tr("{name} 副本").format(name=source.name),
            "reading": self.tr("读音"),
            "romaji": self.tr("罗马音"),
        }.get(kind, self.tr("轴{n}").format(n=len(p.tracks) + 1))
        options = RomajiOptions.from_mapping(AppSettings().get("auto_check", {}))
        track = derive_track(source, self._name(base), kind, options)
        self.install_tracks([track])
        self.rename(self.tabs.currentIndex())

    def _delete_current(self):
        if self.project:
            self.remove(self.project.active_track_id)

    def remove(self, tid):
        p = self.project
        if len(p.tracks) <= 1 or self._busy():
            return
        track = p.track_by_id(tid)
        if not message_question(
            self.editor,
            self.tr("删除歌词轴"),
            self.tr("删除「{name}」及其中的 {n} 行歌词？可撤销。").format(
                name=track.name, n=len(track.sentences)
            ),
            yes_text=self.tr("删除"),
            default_cancel=True,
        ):
            return
        if p is not self.project or track not in p.tracks:
            return
        self.save_cursor()
        remaining = [t for t in p.tracks if t is not track]
        active = p.active_track_id
        if active == tid:
            index = p.tracks.index(track)
            candidates = [t for t in remaining if t.visible] or remaining
            active = min(candidates, key=lambda t: abs(p.tracks.index(t) - index)).id
        self._run(
            TrackLayoutCommand(
                p, self.tr("删除歌词轴"), tracks=remaining, active_id=active
            )
        )

    def add_lyrics(self, name, sentences, singers):
        for singer in singers:
            singer.is_default = False
        self.install_tracks(
            [LyricTrack(name=self._name(name), sentences=sentences)], singers
        )

    def _choose_lyrics(self):
        path, _ = QFileDialog.getOpenFileName(
            self.editor,
            self.tr("从歌词文件添加新轴"),
            "",
            self.tr(
                "歌词文件 (*.lrc *.txt *.kra *.krl *.srt *.ass *.ttml);;所有文件 (*.*)"
            ),
        )
        if path:
            if Path(path).suffix.lower() == ".sug":
                self.import_sug(path)
            else:
                self.editor._file_loader.load_lyrics(
                    path, new_track_name=Path(path).stem
                )

    def _choose_sug(self):
        path, _ = QFileDialog.getOpenFileName(
            self.editor, self.tr("从 SUG 工程导入歌词轴"), "", "SUG (*.sug)"
        )
        if path:
            self.import_sug(path)

    def import_sug_text(self, content):
        try:
            data = json.loads(content.strip())
            source = SugProjectParser._dict_to_project(
                SugMigrator.migrate(data, data.get("version", "1.0"))
            )
        except Exception as exc:
            self.editor._show_runtime_error(str(exc))
            return
        self._pick(source, self.tr("剪贴板"))

    def import_sug(self, path):
        if self._busy() or self._import_task:
            return
        target = self.project

        def loaded(source, file_path, _extras):
            if self.project is target and not self._busy():
                self._pick(source, Path(file_path).name)

        self._import_task = task_runner.start_task(
            self.editor,
            ProjectLoadWorker(path),
            on_finished=loaded,
            on_error=self.editor._show_runtime_error,
            on_done=self._import_done,
        )

    def _import_done(self):
        self._import_task = None

    def _pick(self, source, title):
        destination = self.project
        dlg = ImportTracksDialog(source, title, self.editor)
        if dlg.exec() and destination is self.project:
            tracks, singers = import_tracks(
                destination,
                source,
                dlg.selected(),
                keep_groups=dlg.keep_groups.isChecked(),
                reuse_names=dlg.reuse.isChecked(),
            )
            self.install_tracks(tracks, singers)

    def copy_times(self, from_current=False):
        if self._busy() or len(self.project.tracks) < 2:
            return
        p = self.project
        ranges = self.editor._collect_selected_char_ranges()
        selection = (
            (min(r[0] for r in ranges), max(r[0] for r in ranges)) if ranges else None
        )
        dlg = CopyLineTimesDialog(p, selection, self.editor, from_current=from_current)
        if not dlg.exec() or p is not self.project:
            return
        target = dlg.target_track
        self.select(target.id)
        if p.active_track_id != target.id:
            return
        cmd = SentenceSnapshotCommand(
            p,
            deepcopy(target.sentences),
            dlg.candidate.sentences,
            self.tr("跨轴复制行时间戳"),
        )
        cmd.undo_position = cmd.redo_position = target.cursor[:2]
        self._run(cmd)

    def _context(self, pos):
        idx = self.tabs.tabAt(pos)
        if idx < 0 or self._busy():
            return
        tid = self.tabs.tabData(idx)
        menu = RoundMenu(parent=self)
        menu.addAction(
            Action(
                FIF.EDIT, self.tr("重命名"), menu, triggered=lambda: self.rename(idx)
            )
        )
        menu.addAction(
            Action(
                FIF.COPY,
                self.tr("复制轴"),
                menu,
                triggered=lambda: self.create("copy", tid),
            )
        )
        if len(self.project.tracks) > 1:
            menu.addAction(
                Action(
                    FIF.DELETE,
                    self.tr("删除轴"),
                    menu,
                    triggered=lambda: self.remove(tid),
                )
            )
        menu.exec(self.tabs.mapToGlobal(pos))

    def _new_menu(self):
        if self._busy():
            return
        menu = RoundMenu(parent=self)
        menu.addAction(
            Action(
                FIF.ADD,
                self.tr("新建空白轴"),
                menu,
                triggered=lambda: self.create("empty"),
            )
        )
        menu.addAction(
            Action(
                FIF.COPY,
                self.tr("复制当前轴"),
                menu,
                triggered=lambda: self.create("copy"),
            )
        )
        sub = RoundMenu(self.tr("基于当前轴创建"), menu)
        sub.setIcon(FIF.EDIT)
        for kind, name in (
            ("structure", self.tr("仅复制行结构")),
            ("times", self.tr("复制行结构和行时间戳")),
            ("untimed", self.tr("复制歌词并清除时间戳")),
            ("reading", self.tr("从注音生成读音")),
            ("romaji", self.tr("从注音生成罗马音")),
        ):
            sub.addAction(
                Action(
                    name, sub, triggered=lambda checked=False, k=kind: self.create(k)
                )
            )
        menu.addMenu(sub)
        if len(self.project.tracks) > 1:
            menu.addAction(
                Action(
                    FIF.DATE_TIME,
                    self.tr("复制行时间戳到已有轴…"),
                    menu,
                    triggered=lambda: self.copy_times(True),
                )
            )
        menu.addSeparator()
        menu.addAction(
            Action(
                FIF.FOLDER,
                self.tr("从歌词文件导入…"),
                menu,
                triggered=self._choose_lyrics,
            )
        )
        menu.addAction(
            Action(
                FIF.DOCUMENT,
                self.tr("从 SUG 工程导入…"),
                menu,
                triggered=self._choose_sug,
            )
        )
        menu.addAction(
            Action(FIF.PASTE, self.tr("从剪贴板创建"), menu, triggered=self._paste)
        )
        if len(self.project.tracks) > 1:
            menu.addSeparator()
            text = (
                self.tr("隐藏参考轴注音")
                if self.editor.preview._reference_ruby
                else self.tr("显示参考轴注音")
            )
            menu.addAction(Action(FIF.VIEW, text, menu, triggered=self._toggle_ruby))
        menu.exec(self.add.mapToGlobal(self.add.rect().bottomLeft()))

    def _toggle_ruby(self):
        self.editor.preview._reference_ruby = not self.editor.preview._reference_ruby
        self.editor.preview.refresh_reference_tracks()

    def _paste(self):
        self.editor._file_loader.load_lyrics_from_text(
            QApplication.clipboard().text(),
            new_track_name=self.tr("轴{n}").format(n=len(self.project.tracks) + 1),
        )
