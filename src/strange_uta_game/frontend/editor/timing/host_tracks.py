"""宿主批量传入歌词。只有所有来源均解析成功后才交给主线程安装。"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass

from PyQt6.QtCore import QObject, pyqtSignal

from strange_uta_game.backend.application.lyric_tracks import (
    auto_groups,
    copy_line_times,
    row_times,
    unique_name,
)
from strange_uta_game.backend.application.singer_service import SingerService
from strange_uta_game.backend.domain import LyricTrack, Project, Sentence
from strange_uta_game.frontend.settings.app_settings import AppSettings
from strange_uta_game.messages import ui_text


@dataclass(frozen=True)
class _Source:
    name: str
    content: str | list
    is_translation: bool = False


def _sources(main, translation, extra_tracks, main_name, mode) -> list[_Source]:
    """在受理请求时固定顺序和内容。宿主返回后仍可复用原列表。"""
    if mode not in ("create", "replace", "append"):
        raise ValueError(ui_text("请指定有效的歌词轴导入方式"))
    if main is None and mode != "append":
        raise ValueError(ui_text("请提供主轴歌词"))
    if extra_tracks is not None and not isinstance(extra_tracks, dict):
        raise ValueError(ui_text("其他歌词轴应按轴名传入"))
    result = []

    def add(name, content, *, is_translation=False):
        if not isinstance(name, str) or not name.strip() or len(name.splitlines()) != 1:
            raise ValueError(ui_text("歌词轴名称应为一行非空文本"))
        name = name.strip()
        if any(t.name == name for t in result):
            raise ValueError(
                ui_text("本次导入包含重名歌词轴「{name}」").format(name=name)
            )
        if isinstance(content, str):
            content = content.lstrip("\ufeff")
            if not content.strip():
                raise ValueError(
                    ui_text("「{name}」没有可导入的歌词").format(name=name)
                )
        elif isinstance(content, (list, tuple)) and content:
            content = deepcopy(list(content))
        else:
            raise ValueError(
                ui_text("「{name}」需要歌词文本或非空行列表").format(name=name)
            )
        result.append(_Source(name, content, is_translation))

    if main is not None:
        add(main_name, main)
    if translation is not None and not (
        isinstance(translation, str) and not translation.strip()
    ):
        add("中文翻译", translation, is_translation=True)
    for name, content in (extra_tracks or {}).items():
        add(name, content)
    if not result:
        raise ValueError(ui_text("没有可导入的歌词"))
    return result


def _singer_id(project: Project, name: str | None) -> str:
    if name is None:
        return project.get_default_singer().id
    if not isinstance(name, str) or not name.strip():
        raise ValueError(ui_text("演唱者名称不能为空"))
    name = name.strip()
    matches = [s for s in project.singers if s.name == name]
    if len(matches) > 1:
        raise ValueError(
            ui_text("工程中有多位名为「{name}」的演唱者").format(name=name)
        )
    if matches:
        return matches[0].id
    return SingerService(project).add_singer(name=name).id


def _row(item, project: Project) -> Sentence:
    if item is None or isinstance(item, str):
        item = {"text": item or ""}
    if not isinstance(item, dict) or set(item) - {
        "text",
        "start_ms",
        "end_ms",
        "singer",
    }:
        raise ValueError(ui_text("歌词行仅接受 text、start_ms、end_ms、singer 字段"))
    text = item.get("text")
    if not isinstance(text, str) or "\r" in text or "\n" in text:
        raise ValueError(ui_text("text 应为一行文本"))
    start, end = item.get("start_ms"), item.get("end_ms")
    if any(t is not None and (type(t) is not int or t < 0) for t in (start, end)):
        raise ValueError(ui_text("时间戳应为非负整数毫秒"))
    if start is not None and end is not None and end < start:
        raise ValueError(ui_text("行尾时间不能早于行首"))
    sid = _singer_id(project, item.get("singer"))
    if not text:
        return Sentence(singer_id=sid, template_start_ms=start, template_end_ms=end)
    row = Sentence.from_text(text, sid)
    if start is not None:
        row.characters[0].add_timestamp(start)
    if end is not None:
        row.characters[-1].set_sentence_end_ts(end)
    return row


def _parse(source: _Source, project: Project, settings: dict) -> list[Sentence]:
    from .lyric_loader import detect_lyric_format, parse_lyric_content

    content = source.content
    if isinstance(content, str):
        if detect_lyric_format(content) != "text":
            rows, _, singers, _ = parse_lyric_content(
                content,
                project.get_default_singer().id,
                project.singers,
                skip_settings_sync=True,
                preserve_lrc_gaps=True,
                **settings,
            )
            for singer in singers:
                singer.is_default = False
                project.add_singer(singer)
            return rows
        content = content.splitlines()
    rows = []
    for n, item in enumerate(content, 1):
        try:
            rows.append(_row(item, project))
        except ValueError as exc:
            raise ValueError(
                ui_text("第 {n} 行，{error}").format(n=n, error=exc)
            ) from exc
    return rows


class HostTracksWorker(QObject):
    """只使用请求中的值和独立的歌手副本，工作线程不持有正在编辑的工程。"""

    finished = pyqtSignal(object, object)  # tracks, added_singers
    error = pyqtSignal(str)

    def __init__(
        self,
        project,
        *,
        main,
        translation,
        extra_tracks,
        main_name,
        mode,
        copy_translation_times,
        split_by_singer,
    ):
        super().__init__()
        self.sources = _sources(main, translation, extra_tracks, main_name, mode)
        self.names = {t.name for t in project.tracks} if mode == "append" else set()
        self.stage = Project(singers=deepcopy(project.singers))
        self.existing_ids = {s.id for s in self.stage.singers}
        self.split = split_by_singer
        self.copy_times = copy_translation_times
        self.clock = None
        if (
            main is None
            and copy_translation_times
            and any(t.is_translation for t in self.sources)
        ):
            # 仅追加译文时，复制工程主输出轴的行边界，避免深拷贝整首歌及其注音。
            primary = project.track_by_id(project.primary_track_id)
            self.clock = LyricTrack()
            for row in primary.sentences:
                start, end = row_times(row)
                self.clock.sentences.append(
                    Sentence(
                        singer_id=row.singer_id,
                        template_start_ms=start,
                        template_end_ms=end,
                    )
                )
        settings = AppSettings()
        self.settings = {
            "auto_check_flags": settings.get_all().get("auto_check", {}),
            "user_dict": settings.load_effective_dictionary(),
            "annotate_katakana_with_english": settings.get(
                "ruby_dictionary.annotate_katakana_with_english", False
            ),
            "software_compensation_ms": settings.get(
                "export.software_compensation_ms", 0
            ),
        }

    def run(self):
        try:
            try:
                from winrt._winrt import STA, init_apartment

                init_apartment(STA)
            except Exception:
                pass
            tracks = []
            for source in self.sources:
                rows = _parse(source, self.stage, self.settings)
                # 纯时间标签和显式空行列表都是待填模板，只有元数据的文件则拒绝。
                if not rows or (
                    isinstance(source.content, str)
                    and not any(
                        r.text.strip() or r.template_start_ms is not None for r in rows
                    )
                ):
                    raise ValueError(ui_text("没有可导入的歌词"))
                name = unique_name(source.name, self.names)
                self.names.add(name)
                track = LyricTrack(name=name, sentences=rows)
                if source.is_translation and self.copy_times:
                    clock = self.clock or tracks[0]
                    track.sentences = copy_line_times(clock, track).sentences
                if self.split:
                    track.axis_groups = auto_groups(self.stage, track)
                tracks.append(track)
            additions = [s for s in self.stage.singers if s.id not in self.existing_ids]
        except Exception as exc:
            self.error.emit(
                ui_text("导入「{name}」失败，{error}").format(
                    name=source.name, error=exc
                )
            )
            return
        self.finished.emit(tracks, additions)
