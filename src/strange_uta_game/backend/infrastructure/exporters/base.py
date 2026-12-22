"""导出器基础模块。

定义导出器接口和基础实现。
"""

from abc import ABC, abstractmethod
from copy import copy
from pathlib import Path
from typing import Optional, Set

from strange_uta_game.messages import ui_text
from strange_uta_game.backend.domain import Project, Sentence


def get_default_singer_id(project: Project) -> Optional[str]:
    """沿用导出规则，旧工程没有默认标记时取首位演唱者。"""
    for singer in project.singers:
        if singer.is_default:
            return singer.id
    return project.singers[0].id if project.singers else None


def normalize_singer_id(
    singer_id: Optional[str],
    default_singer_id: Optional[str],
    known_singer_ids: Optional[Set[str]] = None,
) -> Optional[str]:
    """未知或已删除的演唱者归入默认演唱者。"""
    if not singer_id or singer_id in ("?", "未知"):
        return default_singer_id
    if known_singer_ids is not None and singer_id not in known_singer_ids:
        return default_singer_id
    return singer_id


class ExportError(Exception):
    """导出错误"""

    pass


class IExporter(ABC):
    """导出器接口

    所有导出器必须实现此接口。
    """

    @property
    @abstractmethod
    def name(self) -> str:
        """导出器名称"""
        pass

    @property
    @abstractmethod
    def description(self) -> str:
        """导出器描述"""
        pass

    @property
    @abstractmethod
    def file_extension(self) -> str:
        """文件扩展名（如 '.lrc'）"""
        pass

    @property
    @abstractmethod
    def file_filter(self) -> str:
        """文件选择器过滤字符串（如 'LRC 文件 (*.lrc)'）"""
        pass

    def ensure_extension(self, file_path: str) -> str:
        """确保文件路径有正确的扩展名"""
        path = Path(file_path)
        if path.suffix.lower() == self.file_extension.lower():
            return file_path
        # 「v1.2」类名称的末段是纯数字，不是扩展名：整体追加目标扩展名，
        # 不能用 with_suffix 把「.2」误替换掉（v1.2 → v1.lrc 丢内容）
        if path.suffix and path.suffix[1:].isdigit():
            return f"{file_path}{self.file_extension}"
        return str(path.with_suffix(self.file_extension))

    @abstractmethod
    def export(
        self, project: Project, file_path: str, *, singer_ids: Optional[Set[str]] = None
    ) -> None:
        """导出项目到文件

        Args:
            project: 项目对象
            file_path: 导出文件路径
            singer_ids: 本文件包含的演唱者 / 角色 ID，None 表示不筛选

        Raises:
            ExportError: 导出失败
        """
        pass


class BaseExporter(IExporter):
    """导出器基类

    提供通用的导出功能。
    """

    def _validate_project(self, project: Project) -> None:
        """验证项目是否可导出"""
        if not project:
            raise ExportError(ui_text("项目为空"))

        if not project.sentences:
            raise ExportError(ui_text("项目没有歌词行"))

    @staticmethod
    def _filter_sentence(
        sentence: Sentence,
        singer_ids: Set[str],
        default_singer_id: Optional[str],
        known_singer_ids: Optional[Set[str]],
    ) -> Optional[Sentence]:
        """按字筛选，保留原有排版空行，整行被筛掉时不额外插入空行。"""
        kept = []
        for char in sentence.characters:
            singer_id = normalize_singer_id(
                char.singer_id or sentence.singer_id, default_singer_id, known_singer_ids
            )
            if singer_id is None or singer_id not in singer_ids:
                # 不能把不再相邻的字拼成连词，否则会串联不同片段的注音。
                if kept and kept[-1].linked_to_next:
                    kept[-1] = copy(kept[-1])
                    kept[-1].linked_to_next = False
                continue
            # 固化行级回退结果，避免调整行演唱者后改变其他字的归属。
            # 浅拷贝保留已补偿的 global_timestamps，不重新构造 Character。
            if char.singer_id != singer_id:
                char = copy(char)
                char.singer_id = singer_id
            kept.append(char)

        if not any(ch.char.strip() for ch in kept):
            if sentence.text.strip() or (not kept and sentence.has_timetags):
                return None
        filtered = copy(sentence)
        filtered.characters = kept
        if kept:
            filtered.singer_id = kept[0].singer_id
        return filtered

    def _format_timestamp(self, timestamp_ms: int, format_type: str = "lrc",
                          precision_ms: bool = False) -> str:
        """格式化时间戳

        调用方传入的 timestamp_ms 应已是软件渲染所用的全局时间戳
        （即 Character.global_timestamps / global_sentence_end_ts 等），
        本方法只负责数字到字符串的格式化，不再二次叠加任何偏移。

        Args:
            timestamp_ms: 毫秒时间戳
            format_type: 格式类型 ('lrc', 'ass', 'nicokara')
            precision_ms: 是否使用毫秒精度（3位）而非厘秒（2位），仅对 lrc 格式有效

        Returns:
            格式化后的时间字符串
        """
        timestamp_ms = max(0, timestamp_ms)
        total_seconds = timestamp_ms / 1000
        minutes = int(total_seconds // 60)
        seconds = int(total_seconds % 60)

        if format_type == "lrc":
            if precision_ms:
                millis = timestamp_ms % 1000
                return f"[{minutes:02d}:{seconds:02d}.{millis:03d}]"
            else:
                centis = int((timestamp_ms % 1000) / 10)
                return f"[{minutes:02d}:{seconds:02d}.{centis:02d}]"
        elif format_type == "ass":
            # H:MM:SS.cc
            hours = minutes // 60
            minutes = minutes % 60
            centis = int((timestamp_ms % 1000) / 10)
            return f"{hours:d}:{minutes:02d}:{seconds:02d}.{centis:02d}"
        elif format_type == "nicokara":
            # mm:ss.xx
            centis = int((timestamp_ms % 1000) / 10)
            return f"{minutes:02d}:{seconds:02d}.{centis:02d}"
        else:
            # 默认格式
            centis = int((timestamp_ms % 1000) / 10)
            return f"{minutes:02d}:{seconds:02d}.{centis:02d}"


class FilteredProjectExporter(BaseExporter):
    """按组生成只读的项目视图，供直接遍历歌词的文件格式共用。"""

    @staticmethod
    def _find_sentence_end_ts(sentence: Sentence) -> Optional[int]:
        """查找最后一拍之后的释放时间，跳过无时间戳的标点等尾字。"""
        for char in reversed(sentence.characters):
            if char.is_sentence_end and char.global_sentence_end_ts is not None:
                return char.global_sentence_end_ts
            if char.global_timestamps:
                # 句尾可能归其他组。不能把最后一拍之前的句中停顿当作行尾。
                break
        return None

    def export(
        self, project: Project, file_path: str, *, singer_ids: Optional[Set[str]] = None
    ) -> None:
        self._validate_project(project)
        if singer_ids is not None:
            default_id = get_default_singer_id(project)
            known_ids = {s.id for s in project.singers}
            sentences = []
            for sentence in project.sentences:
                filtered = self._filter_sentence(sentence, singer_ids, default_id, known_ids)
                if filtered is not None:
                    sentences.append(filtered)
            if not sentences:
                raise ExportError(ui_text("导出范围内没有歌词行"))
            # 每个任务共享同一工程快照。换掉当前文件的行列表，统计和时间计算
            # 也随分组变化，同时不改动下一组的输入。
            project = copy(project)
            project.sentences = sentences
        self._write(project, self.ensure_extension(file_path))

    @abstractmethod
    def _write(self, project: Project, file_path: str) -> None:
        """按当前格式写入选中的歌词。"""
