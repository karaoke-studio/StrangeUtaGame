"""歌词轴操作。编辑与导出共享同一份轴、分组和来源身份。"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, field
from uuid import uuid4

from strange_uta_game.backend.application.romaji_track import romaji_row
from strange_uta_game.backend.domain import (
    AxisGroup,
    LyricTrack,
    Project,
    Sentence,
    Singer,
)
from strange_uta_game.backend.domain.models import strip_ruby_pause_chars
from strange_uta_game.backend.infrastructure.exporters.base import (
    get_default_singer_id,
    normalize_singer_id,
)
from strange_uta_game.backend.infrastructure.parsers.romaji import RomajiOptions


def unique_name(base: str, names) -> str:
    names = set(names)
    if base not in names:
        return base
    i = 2
    while f"{base} ({i})" in names:
        i += 1
    return f"{base} ({i})"


def copy_groups(groups: list[AxisGroup]) -> list[AxisGroup]:
    return [AxisGroup(g.name, list(g.singer_ids), g.is_primary) for g in groups]


def used_singers(project: Project, track: LyricTrack) -> list[Singer]:
    default = get_default_singer_id(project)
    known = {s.id for s in project.singers}
    used = {
        normalize_singer_id(ch.singer_id or row.singer_id, default, known)
        for row in track.sentences
        for ch in row.characters
    }
    return [s for s in project.singers if s.enabled and s.id in used]


def auto_groups(project: Project, track: LyricTrack) -> list[AxisGroup]:
    groups = []
    for singer in used_singers(project, track):
        old = next((g for g in track.axis_groups if g.singer_ids == [singer.id]), None)
        group = AxisGroup(
            unique_name(singer.name, (g.name for g in groups)), [singer.id]
        )
        if old:
            group.id = old.id
            group.is_primary = old.is_primary
        groups.append(group)
    if groups and not any(g.is_primary for g in groups):
        groups[0].is_primary = True
    return groups


def row_times(row: Sentence) -> tuple[int | None, int | None]:
    """行首取第一个已打的字，行尾仅取实际的末尾释放点。"""
    start = next((c.timestamps[0] for c in row.characters if c.timestamps), None)
    end = row.characters[-1].sentence_end_ts if row.characters else None
    return (
        start if start is not None else row.template_start_ms,
        end if end is not None else row.template_end_ms,
    )


def _apply_bounds(row: Sentence, start: int | None, end: int | None) -> None:
    if not row.characters:
        if start is not None:
            row.template_start_ms = start
        if end is not None:
            row.template_end_ms = end
        return
    if start is not None:
        ch = next(
            (c for c in row.characters if c.check_count or c.timestamps),
            row.characters[0],
        )
        ch.check_count = max(1, ch.check_count)
        ch.timestamps[:1] = [start]
        ch.set_offset(ch._global_offset_ms)
        ch.push_to_ruby()
    if end is not None:
        ch = row.characters[-1]
        ch.is_sentence_end = True
        ch.set_sentence_end_ts(end)
        ch.push_to_ruby()
    row.template_start_ms = row.template_end_ms = None


def fill_template(
    old: list[Sentence], rows: list[Sentence], *, by_id: bool = False
) -> None:
    """将模板行时间转到新文字上。编辑按原行 ID，批量替换按行序，显式时间优先。"""
    lookup = {row.id: row for row in old} if by_id else {}
    for index, row in enumerate(rows):
        source = (
            lookup.get(row.id) if by_id else old[index] if index < len(old) else None
        )
        if source is None:
            continue
        if source.template_start_ms is None and source.template_end_ms is None:
            continue
        if not row.characters:
            if not by_id:
                _apply_bounds(row, source.template_start_ms, source.template_end_ms)
            continue
        row.template_start_ms = row.template_end_ms = None
        start, end = row_times(row)
        _apply_bounds(
            row,
            source.template_start_ms if start is None else None,
            source.template_end_ms if end is None else None,
        )


def is_blank_row(row: Sentence) -> bool:
    """同时识别空模板和编辑器在行尾按 Enter 时产生的占位空格。"""
    return not row.characters or (
        len(row.characters) == 1
        and row.characters[0].char == " "
        and not row.has_timetags
        and row.characters[0].check_count == 0
        and not row.characters[0].ruby
        and not row.characters[0].is_sentence_end
    )


def fill_blank_rows(
    project: Project, first: int, lines: list[str], *, advance: bool = False
) -> list[Sentence]:
    """从当前空位逐行填写。复用空模板，碰到已有歌词就插入，保留后文。"""
    rows = deepcopy(project.sentences)
    default = project.get_default_singer().id
    while len(rows) < first:
        rows.append(Sentence(singer_id=default))
    for index, text in enumerate(lines, first):
        if index == len(rows) or not is_blank_row(rows[index]):
            singer = rows[index - 1].singer_id if index else default
            rows.insert(index, Sentence(singer_id=singer))
        row = rows[index]
        if text:
            row.characters = Sentence.from_text(text, row.singer_id).characters
    if advance:
        index = first + len(lines)
        if index == len(rows) or not is_blank_row(rows[index]):
            rows.insert(index, Sentence(singer_id=rows[index - 1].singer_id))
    return rows


@dataclass
class TimeCopy:
    sentences: list[Sentence]
    changed: int = 0
    conflicts: list[int] = field(default_factory=list)
    unmatched: int = 0


def copy_line_times(
    source: LyricTrack,
    target: LyricTrack,
    *,
    start: bool = True,
    end: bool = True,
    mode: str = "missing",
    first: int = 0,
    last: int | None = None,
) -> TimeCopy:
    """返回可撤销的候选歌词。按绝对行号配对，跳过缺失、无来源和时间冲突的行。"""
    if mode not in ("missing", "overwrite", "clear"):
        raise ValueError(mode)
    result = TimeCopy(deepcopy(target.sentences))
    stop = max(len(source.sentences), len(target.sentences))
    if last is not None:
        stop = min(last + 1, stop)
    for i in range(max(0, first), stop):
        if i >= min(len(source.sentences), len(target.sentences)):
            result.unmatched += 1
            continue
        head, tail = row_times(source.sentences[i])
        old = target.sentences[i]
        old_head, old_tail = row_times(old)
        if not start or (mode == "missing" and old_head is not None):
            head = None
        if not end or (mode == "missing" and old_tail is not None):
            tail = None
        if head is None and tail is None:
            continue
        new = result.sentences[i]
        if mode == "clear":
            new.clear_times()
        _apply_bounds(new, head, tail)
        times = [ts for c in new.characters for ts in c.all_timestamps]
        if not times:
            times = [t for t in row_times(new) if t is not None]
        if any(a > b for a, b in zip(times, times[1:])):
            result.conflicts.append(i + 1)
            result.sentences[i] = deepcopy(old)
        elif old != new:
            result.changed += 1
    return result


def _fresh_ids(track: LyricTrack) -> None:
    track.id = str(uuid4())
    track.visible = True
    track.axis_groups = copy_groups(track.axis_groups)
    ids = {row.id: str(uuid4()) for row in track.sentences}
    for row in track.sentences:
        row.id = ids[row.id]
        if row.aux_parent_id:
            row.aux_parent_id = ids.get(row.aux_parent_id, "")
        for char in row.characters:
            char.selected_checkpoint_idx = None


def _corresponding_beat(
    source: Sentence, result: Sentence, char: int, cp: int
) -> tuple[int, int]:
    """源字拆成多个罗马字母后，按行内拍序恢复选中位置，含句中释放点。"""
    if not 0 <= char < len(source.characters):
        return 0, 0
    ordinal = sum(c.total_timing_points for c in source.characters[:char])
    ordinal += cp if source.characters[char].total_timing_points else -1
    ordinal = max(0, ordinal)
    for i, glyph in enumerate(result.characters):
        if ordinal < glyph.total_timing_points:
            return i, ordinal
        ordinal -= glyph.total_timing_points
    return 0, 0


def derive_track(
    source: LyricTrack, name: str, kind: str, options: RomajiOptions | None = None
) -> LyricTrack:
    if kind in ("copy", "untimed"):
        result = deepcopy(source)
        _fresh_ids(result)
        result.name = name
        if kind == "untimed":
            for row in result.sentences:
                row.clear_times()
        return result
    if kind not in ("empty", "structure", "times", "reading", "romaji"):
        raise ValueError(kind)
    result = LyricTrack(name=name)
    if kind == "empty":
        return result
    for original in source.sentences:
        if kind == "romaji":
            result.sentences.append(romaji_row(original, options))
            continue
        row = Sentence(singer_id=original.singer_id, song_part=original.song_part)
        if kind == "reading":
            for word in original.words:
                text = strip_ruby_pause_chars(word.ruby_text) or word.text
                if not text:
                    continue
                sid = word.characters[0].singer_id or row.singer_id
                part = Sentence.from_text(text, sid)
                part.characters[-1].is_sentence_end = False
                part.characters[-1].is_line_end = False
                row.characters.extend(part.characters)
            if row.characters:
                row.characters[-1].is_sentence_end = row.characters[-1].is_line_end = (
                    True
                )
        if kind != "structure":
            _apply_bounds(row, *row_times(original))
        result.sentences.append(row)
    line, char, cp = source.cursor
    if 0 <= line < len(result.sentences):
        position = (0, 0)
        if kind == "romaji":
            position = _corresponding_beat(
                source.sentences[line], result.sentences[line], char, cp
            )
        result.cursor = (line, *position)
    return result


def import_tracks(
    project: Project,
    source: Project,
    ids: list[str],
    *,
    keep_groups: bool = True,
    reuse_names: bool = False,
    shift_ms: int | None = None,
) -> tuple[list[LyricTrack], list[Singer]]:
    """准备跨工程导入，不修改任一输入。只带入所选轴引用的演唱者。"""
    tracks = [deepcopy(source.track_by_id(tid)) for tid in ids]
    used = set()
    for track in tracks:
        if not keep_groups:
            track.axis_groups = []
        for group in track.axis_groups:
            used.update(group.singer_ids)
        for row in track.sentences:
            used.add(row.singer_id)
            used.update(ch.singer_id for ch in row.characters)
    additions = []
    mapping = {}
    names = [t.name for t in project.tracks]
    for singer in source.singers:
        if singer.id not in used:
            continue
        existing = project.get_singer(singer.id)
        if not existing:
            existing = next(
                (
                    s
                    for s in project.singers
                    if s.name == singer.name
                    and (
                        reuse_names
                        or (s.color, s.color_mode, s.split_colors, s.ttml_role, s.group)
                        == (
                            singer.color,
                            singer.color_mode,
                            singer.split_colors,
                            singer.ttml_role,
                            singer.group,
                        )
                    )
                ),
                None,
            )
        if existing:
            mapping[singer.id] = existing.id
        else:
            new = deepcopy(singer)
            new.name = unique_name(
                new.name, (s.name for s in project.singers + additions)
            )
            new.is_default = new.is_placeholder = False
            new.display_priority = len(project.singers) + len(additions)
            additions.append(new)
            mapping[singer.id] = new.id
    default_id = project.get_default_singer().id
    delta = (
        shift_ms
        if shift_ms is not None
        else ((source.global_offset_ms or 0) - (project.global_offset_ms or 0))
    )
    for track in tracks:
        _fresh_ids(track)
        track.name = unique_name(track.name, names)
        names.append(track.name)
        for group in track.axis_groups:
            group.singer_ids = list(
                dict.fromkeys(mapping.get(sid, sid) for sid in group.singer_ids)
            )
        for row in track.sentences:
            row.singer_id = mapping.get(row.singer_id, default_id)
            if delta:
                row.shift_times(delta)
            for ch in row.characters:
                ch.singer_id = mapping.get(ch.singer_id, row.singer_id)
                ch.set_offset(project.global_offset_ms or 0)
                ch.push_to_ruby()
    return tracks, additions
