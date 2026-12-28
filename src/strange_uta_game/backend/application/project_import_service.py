"""项目导入服务 — 解析歌词文件，或将已解析的歌词写入项目。

Public API
----------
- :class:`ProjectImportError` — 统一异常类型
- :meth:`ProjectImportService.load_lyrics_from_file` — 从文件路径加载歌词为 Sentence 列表
- :meth:`ProjectImportService.apply_parsed_lyrics` — 将歌词、演唱者和元数据写入项目
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Dict, List, Tuple

from strange_uta_game.backend.domain import Project, Sentence, Singer
from strange_uta_game.messages import ui_text


class ProjectImportError(Exception):
    """项目导入相关错误的统一异常类型。"""


# 内联格式特征： [<idx>|HH:MM:SS]（分钟段 \d{2,}：与 inline_format 的
# _TAG_RE 一致，长曲 ≥100 分钟的时间戳同样能被识别 —— F15）
_INLINE_PATTERN = re.compile(r"\[\d+\|\d{2,}:\d{2}:\d{2}\]")
# LRC 风格时间标签： [MM:SS.xx] 或 [MM:SS:xx]
_LRC_PATTERN = re.compile(r"\[\d{1,2}:\d{2}[.:]\d{2,3}\]")


def _apply_ttml_singer_updates(project: Project, updates: dict) -> None:
    """在主线程补齐来源信息，不改写已有歌手的颜色、名称和 TTML 身份。"""
    for singer in project.singers:
        imported = updates.get(singer.id)
        if imported is None or singer.ttml_agent_id or singer.ttml_role:
            continue
        if singer.is_placeholder and not project.sentences:
            singer.rename(imported.name)
            singer.change_color(imported.color)
        if singer.name == imported.name:
            singer.adopt_ttml_agent(imported)


def _apply_lyric_metadata(project: Project, metadata: dict) -> None:
    """整首导入时应用来源格式提供的工程信息。"""
    if tags := metadata.get("nicokara_tags"):
        project.nicokara_tags = tags
    target = project.metadata
    if target is None:
        return
    title = str(metadata.get("title") or "").strip()
    if title and (target.title or "").strip() in ("", "Untitled", "未命名"):
        target.title = title
    if metadata.get("format") != "ttml":
        return
    for field in ("artist", "album"):
        value = str(metadata.get(field) or "").strip()
        if value and not (getattr(target, field) or "").strip():
            setattr(target, field, value)
    # 宿主向已有歌词的项目导入时，保留原语言及平台标识。
    if not project.sentences:
        language = str(metadata.get("language") or "").strip()
        if language:
            target.language = language
        extra = metadata.get("extra")
        if isinstance(extra, dict) and isinstance(target.extra, dict):
            target.extra.update(extra)


class ProjectImportService:
    """歌词文件导入服务。"""

    @staticmethod
    def apply_parsed_lyrics(
        project: Project,
        sentences: list[Sentence],
        new_singers: list[Singer],
        metadata: dict,
    ) -> bool:
        """应用解析结果。空结果返回 False，不改变现有项目。

        解析时已按项目演唱者匹配 ID。只有新项目首次导入 TTML 时，
        才用第一个主唱替换默认占位，保留项目对默认演唱者的引用。
        """
        if not sentences:
            return False

        if updates := metadata.get("_ttml_singer_updates"):
            _apply_ttml_singer_updates(project, updates)
        for singer in new_singers:
            project.add_singer(singer)
        _apply_lyric_metadata(project, metadata)
        # 与撤销/重做一致，整批替换时保留新列表的身份，便于识别旧的异步分析结果。
        project.sentences = sentences
        return True

    @staticmethod
    def load_lyrics_from_file(path: str, default_singer_id: str) -> List[Sentence]:
        """从文件加载歌词并返回 Sentence 列表。

        流程：
        1. 读取 UTF-8 文本；
        2. 若命中内联格式特征，走 :func:`sentences_from_inline_text`；
        3. 否则交给 :class:`LyricParserFactory`；``.txt`` 且含 LRC 时间标签时强制 LRC 解析；
        4. 统一经 :func:`parse_to_sentences` 组装为 :class:`Sentence` 列表。

        Args:
            path: 歌词文件路径（.lrc/.ass/.srt/.txt/.kra/.ttml 等，内部 parser 工厂识别）。
            default_singer_id: 新 Sentence 默认归属的演唱者 ID。

        Returns:
            Sentence 列表（按文件顺序）。

        Raises:
            ProjectImportError: 读取或解析失败时抛出，原始异常附加为 ``__cause__``。
        """
        # 延迟导入，避免 application 层启动时牵扯 infrastructure 重依赖
        from strange_uta_game.backend.infrastructure.parsers.encoding import (
            decode_lyric_bytes,
        )
        from strange_uta_game.backend.infrastructure.parsers.inline_format import (
            sentences_from_inline_text,
        )
        from strange_uta_game.backend.infrastructure.parsers.kasugamuki_format import (
            sentences_from_kasugamuki,
        )
        from strange_uta_game.backend.infrastructure.parsers.lyric_parser import (
            LRCParser,
            LyricParserFactory,
            parse_to_sentences,
        )

        try:
            # 公共编码回退链（E1）：不再纯 utf-8 读一遍使后续回退失效
            content, _encoding = decode_lyric_bytes(Path(path).read_bytes())
        except OSError as e:
            raise ProjectImportError(ui_text("无法读取歌词文件: {e}").format(e=e)) from e
        except UnicodeDecodeError as e:
            raise ProjectImportError(ui_text("无法解码歌词文件: {e}").format(e=e)) from e

        try:
            suffix = Path(path).suffix.lower()
            if suffix == ".krl":
                return sentences_from_kasugamuki(content, default_singer_id)
            if suffix == ".ttml":
                # 该服务没有 Singer 列表，无法新建演唱者；所有 agent 先统一
                # 落到 default_singer_id。需要保留多演唱者时用 TTMLParser + 前端导入。
                from strange_uta_game.backend.infrastructure.parsers.ttml_parser import (
                    TTMLParser,
                    build_aux_singer_specs,
                    build_ttml_sentences,
                )

                document = TTMLParser().parse_document(content)
                name_to_id = {
                    agent.name: default_singer_id
                    for agent in document.agents.values()
                    if agent.name
                }
                aux_specs, aux_name_by_key = build_aux_singer_specs(document)
                for name, _role in aux_specs:
                    name_to_id.setdefault(name, default_singer_id)
                return build_ttml_sentences(
                    document,
                    default_singer_id,
                    name_to_id,
                    aux_name_by_key=aux_name_by_key,
                )
            if _INLINE_PATTERN.search(content):
                return sentences_from_inline_text(content, default_singer_id)

            parsed_lines = LyricParserFactory.parse_file(path)
            if Path(path).suffix.lower() == ".txt" and _LRC_PATTERN.search(content):
                parsed_lines = LRCParser().parse(content)
            return parse_to_sentences(parsed_lines, default_singer_id)
        except ProjectImportError:
            raise
        except Exception as e:  # parser 异常统一包装
            raise ProjectImportError(ui_text("歌词解析失败: {e}").format(e=e)) from e

    @staticmethod
    def load_lyrics_and_meta_from_file(
        path: str, default_singer_id: str
    ) -> Tuple[List[Sentence], Dict[str, object]]:
        """从文件加载歌词及元数据。

        在 :meth:`load_lyrics_from_file` 的基础上额外返回 metadata 字典。
        目前 ASS 格式会返回 ``{"title": ..., "generator": ...}`` 等字段；
        其他格式 metadata 为空字典。

        Args:
            path: 歌词文件路径
            default_singer_id: 默认演唱者 ID

        Returns:
            (sentences, metadata) 元组
        """
        from strange_uta_game.backend.infrastructure.parsers.ass_parser import (
            ASSParser,
        )
        from strange_uta_game.backend.infrastructure.parsers.encoding import (
            decode_lyric_bytes,
        )
        from strange_uta_game.backend.infrastructure.parsers.inline_format import (
            sentences_from_inline_text,
        )
        from strange_uta_game.backend.infrastructure.parsers.kasugamuki_format import (
            sentences_from_kasugamuki,
        )
        from strange_uta_game.backend.infrastructure.parsers.lyric_parser import (
            LRCParser,
            LyricParserFactory,
            parse_to_sentences,
        )

        try:
            # 公共编码回退链（E1）：不再纯 utf-8 读一遍使后续回退失效
            content, _encoding = decode_lyric_bytes(Path(path).read_bytes())
        except OSError as e:
            raise ProjectImportError(ui_text("无法读取歌词文件: {e}").format(e=e)) from e
        except UnicodeDecodeError as e:
            raise ProjectImportError(ui_text("无法解码歌词文件: {e}").format(e=e)) from e

        meta: Dict[str, object] = {}

        try:
            if Path(path).suffix.lower() == ".krl":
                return sentences_from_kasugamuki(content, default_singer_id), {
                    "format": "krl",
                }
            suffix = Path(path).suffix.lower()
            if _INLINE_PATTERN.search(content) and suffix != ".ttml":
                sentences = sentences_from_inline_text(content, default_singer_id)
                return sentences, meta

            if suffix == ".ttml":
                from strange_uta_game.backend.infrastructure.parsers.ttml_parser import (
                    TTMLParser,
                    build_aux_singer_specs,
                    build_ttml_sentences,
                )

                parser = TTMLParser()
                document = parser.parse_document(content)
                name_to_id = {
                    agent.name: default_singer_id
                    for agent in document.agents.values()
                    if agent.name
                }
                aux_specs, aux_name_by_key = build_aux_singer_specs(document)
                for name, _role in aux_specs:
                    name_to_id.setdefault(name, default_singer_id)
                sentences = build_ttml_sentences(
                    document,
                    default_singer_id,
                    name_to_id,
                    aux_name_by_key=aux_name_by_key,
                )
                return sentences, parser.parse_metadata()
            if suffix == ".ass":
                # ASS 走显式分支以拿到 metadata（Title / Generator 等）
                parser = ASSParser()
                parsed_lines = parser.parse(content)
                meta = parser.parse_metadata()
                sentences = parse_to_sentences(parsed_lines, default_singer_id)
                return sentences, meta

            parsed_lines = LyricParserFactory.parse_file(path)
            if suffix == ".txt" and _LRC_PATTERN.search(content):
                parsed_lines = LRCParser().parse(content)
            return parse_to_sentences(parsed_lines, default_singer_id), meta
        except ProjectImportError:
            raise
        except Exception as e:
            raise ProjectImportError(ui_text("歌词解析失败: {e}").format(e=e)) from e
