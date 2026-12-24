"""工程级的歌词轴命令。结构变动保留已有歌词对象和之前的编辑历史。"""

from __future__ import annotations

from copy import deepcopy

from strange_uta_game.backend.domain import AxisGroup, LyricTrack, Project, Singer
from ..singer_service import SingerService
from .base import Command
from .sentence_snapshot import SentenceSnapshotCommand


class ReplaceTrackLyrics(SentenceSnapshotCommand):
    """多轴工程加载歌词不重置工程、音频、元数据或其他轴的撤销历史。"""

    def __init__(self, project, sentences, singers, description):
        from ..lyric_tracks import fill_template

        replacement = deepcopy(sentences)
        fill_template(project.sentences, replacement)
        super().__init__(project, deepcopy(project.sentences), replacement, description)
        self.additions = SingerService(project).prepare_imported_singers(singers)
        self.undo_position = project.active_track.cursor[:2]
        self.redo_position = (0, 0)

    def execute(self):
        self._project.singers.extend(deepcopy(self.additions))
        super().execute()

    def undo(self):
        added = {s.id for s in self.additions}
        self._project.singers = [s for s in self._project.singers if s.id not in added]
        super().undo()


class TrackLayoutCommand(Command):
    def __init__(
        self,
        project: Project,
        description: str,
        *,
        tracks: list[LyricTrack] | None = None,
        active_id: str = "",
        names: dict[str, str] | None = None,
        singers: list[Singer] | None = None,
    ):
        self.project = project
        self._description = description
        self.old_tracks = list(project.tracks)
        self.new_tracks = list(tracks if tracks is not None else project.tracks)
        ids = {t.id for t in self.new_tracks}
        if not ids or len(ids) != len(self.new_tracks):
            raise ValueError("Invalid track layout")
        self.old_active = project.active_track_id
        self.new_active = active_id or self.old_active
        if self.new_active not in ids:
            self.new_active = self.new_tracks[0].id
        self.old_primary = project.primary_track_id
        self.new_primary = (
            self.old_primary if self.old_primary in ids else self.new_tracks[0].id
        )
        self.new_names = names or {}
        self.old_names = {tid: project.track_by_id(tid).name for tid in self.new_names}
        self.added_singers = SingerService(project).prepare_imported_singers(
            singers or []
        )
        self._revealed = None

    @property
    def description(self) -> str:
        return self._description

    def _apply(self, tracks, names, primary, active):
        p = self.project
        p.tracks = list(tracks)
        for tid, name in names.items():
            p.track_by_id(tid).name = name
        p.primary_track_id = primary
        p.select_track(active)
        p._update_timestamp()

    def execute(self):
        # 删除唯一可见轴时会自动打开另一条轴。仅撤回这次自动打开的眼睛，
        # 用户在其他轴上主动修改的显隐状态保持不变。
        self._revealed = next(
            (t for t in self.new_tracks if t.id == self.new_active and not t.visible),
            None,
        )
        self.project.singers.extend(self.added_singers)
        self._apply(self.new_tracks, self.new_names, self.new_primary, self.new_active)

    def undo(self):
        if self.added_singers:
            removed = {s.id for s in self.added_singers}
            self.project.singers = [
                s for s in self.project.singers if s.id not in removed
            ]
        self._apply(self.old_tracks, self.old_names, self.old_primary, self.old_active)
        if self._revealed and self._revealed.id != self.old_active:
            self._revealed.visible = False


class TrackRowsCommand(Command):
    """批量修改多条轴的行，按轴 ID 一起撤销和重做。

    ``after`` 可由后台任务显式传入计算结果；省略时取提交命令时的当前行。
    """

    def __init__(
        self,
        project: Project,
        description: str,
        before: dict,
        after: dict | None = None,
    ):
        self.project = project
        self._description = description
        self.before = before
        self.after = (
            after
            if after is not None
            else {tid: deepcopy(project.track_by_id(tid).sentences) for tid in before}
        )

    @property
    def description(self) -> str:
        return self._description

    def _apply(self, rows):
        for tid, sentences in rows.items():
            self.project.track_by_id(tid).sentences = deepcopy(sentences)
        self.project._update_timestamp()

    def execute(self):
        self._apply(self.after)

    def undo(self):
        self._apply(self.before)


class TrackGroupsCommand(Command):
    def __init__(
        self,
        project: Project,
        description: str,
        groups: dict[str, list[AxisGroup]],
        primary_id: str = "",
    ):
        self.project = project
        self._description = description
        self.before = {
            tid: deepcopy(project.track_by_id(tid).axis_groups) for tid in groups
        }
        self.after = deepcopy(groups)
        self.old_primary = project.primary_track_id
        self.new_primary = primary_id or self.old_primary

    @property
    def description(self) -> str:
        return self._description

    def _apply(self, groups, primary):
        for tid, items in groups.items():
            track = self.project.track_by_id(tid)
            track.axis_groups = deepcopy(items)
            track.normalize_groups()
        self.project.primary_track_id = primary
        self.project._update_timestamp()

    def execute(self):
        self._apply(self.after, self.new_primary)

    def undo(self):
        self._apply(self.before, self.old_primary)
