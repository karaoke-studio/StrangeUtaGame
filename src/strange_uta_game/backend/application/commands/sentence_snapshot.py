"""句子列表快照撤销命令。

在结构化编辑（批量替换、切片替换、整段重建等）中，先拍下 ``project.sentences``
的深拷贝快照，再让业务代码自由修改，最后把 before/after 两份快照交给本命令，
由 CommandManager 统一纳入 undo/redo 栈。

曾位于 ``frontend/editor/timing/commands.py`` 下，抽入后端通用命令层，
使批量替换、整段重建等非 UI 入口也能复用同一语义。
"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from typing import List, Optional, Tuple

from strange_uta_game.backend.application.commands.base import Command
from strange_uta_game.backend.domain import Project, Sentence


@dataclass(frozen=True)
class LyricSelection:
    """连续选区保留拖选方向，多选还需记录各字的位置和最后选中的字。"""

    anchor: tuple[int, int]
    extent: tuple[int, int]
    extended_chars: frozenset[tuple[int, int]]
    last_selected: tuple[int, int] | None

class SentenceSnapshotCommand(Command):
    """基于 ``project.sentences`` 前后快照的结构化编辑撤销命令。"""

    undo_selection: LyricSelection | None = None

    def __init__(
        self,
        project: Project,
        before_sentences: List[Sentence],
        after_sentences: List[Sentence],
        description: str,
    ):
        self._project = project
        if any(s.template_start_ms is not None or s.template_end_ms is not None
               for s in before_sentences):
            from ..lyric_tracks import fill_template
            fill_template(before_sentences, after_sentences, by_id=True)
        self._before_sentences = before_sentences
        self._after_sentences = after_sentences
        self._description = description
        self.undo_position: Optional[Tuple[int, int]] = None
        """撤销后应恢复的光标位置 ``(line_idx, char_idx)``。"""
        self.redo_position: Optional[Tuple[int, int]] = None
        """重做后应恢复的光标位置 ``(line_idx, char_idx)``。"""
        self.move_cp: bool = True
        """撤销/重做后是否需要调用 timing_service.move_to_checkpoint 同步打轴位置。"""

    def execute(self) -> None:
        self._project.sentences = deepcopy(self._after_sentences)
        self._project._update_timestamp()

    def replace_result(self, sentences: List[Sentence]) -> None:
        """把异步处理结果并入当前命令，保留原撤销位置和操作前快照。"""
        self._after_sentences = sentences
        self.execute()

    def undo(self) -> None:
        self._project.sentences = deepcopy(self._before_sentences)
        self._project._update_timestamp()

    @property
    def description(self) -> str:
        return self._description


__all__ = ["LyricSelection", "SentenceSnapshotCommand"]
