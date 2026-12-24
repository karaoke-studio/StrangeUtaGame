"""从编辑轴构造独立输出与组合导出视图。不会改变编辑轴、可见性或原始歌词。"""

from __future__ import annotations

from copy import copy
from dataclasses import dataclass

from strange_uta_game.backend.domain import AxisGroup, LyricTrack, Project, Sentence
from strange_uta_game.messages import ui_text

from .lyric_tracks import row_times


@dataclass(frozen=True)
class TrackOutput:
    track: LyricTrack
    group: AxisGroup | None
    primary: bool

    @property
    def name(self):
        if self.group is None:
            return self.track.name
        return f"{self.track.name}_{self.group.name}"


def output_sources(project: Project, track_ids=None) -> list[TrackOutput]:
    """在轴内拆分演唱者，再确定整个输出集唯一的主字幕源。"""
    tracks = [t for t in project.tracks if track_ids is None or t.id in track_ids]
    if not tracks:
        return []
    primary = next((t for t in tracks if t.id == project.primary_track_id), tracks[0])
    main = next((g for g in primary.axis_groups if g.is_primary), None)
    if main is None and primary.axis_groups:
        main = primary.axis_groups[0]
    outputs = [
        TrackOutput(track, group, track is primary and group is main)
        for track in tracks
        for group in track.axis_groups or [None]
    ]
    return sorted(outputs, key=lambda item: not item.primary)


def group_singer_ids(project: Project, group: AxisGroup | None) -> list[str] | None:
    """整轴返回 None。显式分组即使已无匹配也保留空名单，避免误导出全部歌词。"""
    if group is None:
        return None
    if not group.singer_ids:
        return [s.id for s in project.singers if s.enabled]
    known = {s.id for s in project.singers}
    return [sid for sid in group.singer_ids if sid in known]


def track_plan(project: Project) -> dict:
    """嵌入用纯值索引。宿主可直接按 ID 访问 project.tracks，不必按名字猜测。"""
    return {
        "project_id": project.id,
        "outputs": [
            {
                "track_id": item.track.id,
                "group_id": item.group.id if item.group is not None else None,
                "name": item.name,
                "is_primary": item.primary,
                "singer_ids": group_singer_ids(project, item.group),
            }
            for item in output_sources(project)
        ],
    }


def _row_text(text: str, base: Sentence) -> Sentence:
    """逐行格式使用基准轴边界，避免照搬其他轴的逐字时间。"""
    row = Sentence.from_text(text, base.singer_id)
    start, end = row_times(base)
    if start is not None:
        row.characters[0].add_timestamp(start)
    if end is not None:
        row.characters[-1].set_sentence_end_ts(end)
    offset = base.characters[0]._global_offset_ms if base.characters else 0
    for ch in row.characters:
        ch.set_offset(offset)
    return row


def combine_tracks(
    project: Project, track_ids, mode: str, *, roles=None, separator=" / "
) -> tuple[Project, dict]:
    """创建单文件任务的输入。按时间合并保持同起点时的标签顺序。"""
    tracks = [project.track_by_id(tid) for tid in track_ids]
    if not tracks or any(t.axis_groups for t in tracks):
        raise ValueError(ui_text("组合导出需要选择未拆分的歌词轴"))
    base = next((t for t in tracks if t.id == project.primary_track_id), tracks[0])
    view = project.for_track(base.id)
    options = {}
    rows = []
    if mode in ("time", "layers"):
        styles = {}
        for layer, track in enumerate(tracks):
            for row in track.sentences:
                rows.append(row)
                if mode == "layers":
                    styles[row.id] = (layer, track.name)
        rows.sort(
            key=lambda row: (
                row.global_timing_start_ms is None,
                row.global_timing_start_ms or 0,
            )
        )
        if styles:
            options["ass_styles"] = styles
    elif mode == "interleave":
        for i in range(max(len(t.sentences) for t in tracks)):
            rows.extend(t.sentences[i] for t in tracks if i < len(t.sentences))
    elif mode in ("same_time", "joined", "multiline"):
        for i in range(max(len(t.sentences) for t in tracks)):
            matching = [t.sentences[i] for t in tracks if i < len(t.sentences)]
            texts = [row.text for row in matching if row.text.strip()]
            if not texts:
                continue
            clock = base.sentences[i] if i < len(base.sentences) else None
            if clock is None or row_times(clock)[0] is None:
                clock = next(
                    (row for row in matching if row_times(row)[0] is not None),
                    matching[0],
                )
            if mode == "same_time":
                rows.extend(_row_text(text, clock) for text in texts)
            else:
                joiner = "\n" if mode == "multiline" else separator
                rows.append(_row_text(joiner.join(texts), clock))
    elif mode == "ttml":
        # TTML 角色由用户指定。原来的主轴/附属行关系只存在于基准轴内部。
        mains = [t for t in tracks if (roles or {}).get(t.id) == "main"]
        if len(mains) != 1:
            raise ValueError(ui_text("TTML 组合导出需要指定一条主歌词轴"))
        base = mains[0]
        rows.extend(base.sentences)
        for order, track in enumerate(tracks):
            if track is base:
                continue
            role = roles[track.id]
            if role not in ("x-translation", "x-roman", "x-bg"):
                raise ValueError(ui_text("请选择 TTML 角色"))
            for i, row in enumerate(track.sentences):
                if not row.text.strip():
                    continue
                parent = base.sentences[i] if i < len(base.sentences) else None
                if parent is None or not parent.text.strip() or parent.aux_role:
                    rows.append(row)
                    continue
                child = copy(row)
                child.aux_role = role
                child.aux_parent_id = parent.id
                child.aux_order = order
                child.aux_begin, child.aux_end = row_times(row)
                rows.append(child)
    else:
        raise ValueError(mode)
    view.sentences = rows
    return view, options
