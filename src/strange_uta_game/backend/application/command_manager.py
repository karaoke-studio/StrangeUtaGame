"""命令管理器 - 实现撤销/重做机制。"""

from dataclasses import dataclass
from typing import List, Optional, Callable
from ..domain import Project
from .commands.base import Command, BatchCommand


@dataclass
class _Entry:
    command: Command
    before: str
    after: str


class CommandManager:
    """命令管理器

    维护撤销栈和重做栈，支持命令的撤销和重做。
    支持状态变更回调。
    """

    def __init__(self, max_history: int = 100):
        """
        Args:
            max_history: 最大历史记录数量
        """
        self._undo_stack: List[_Entry] = []
        self._redo_stack: List[_Entry] = []
        self._project: Optional[Project] = None
        self._max_history = max_history

        # 状态变更回调
        self._on_state_changed: Optional[Callable[[], None]] = None

    def bind_project(self, project: Project) -> None:
        if self._project is not project:
            self.clear()
            self._project = project

    def _track_id(self) -> str:
        return getattr(self._project, "active_track_id", "")

    def _replay(self, entry: _Entry, undo: bool) -> None:
        project = self._project
        previous = self._track_id()
        target = entry.after if undo else entry.before
        switched = bool(project and target and target != previous)
        if switched:
            track = project.track_by_id(target)
            was_visible = track.visible
            project.select_track(target)
        try:
            if undo:
                entry.command.undo()
            else:
                entry.command.redo()
        except Exception:
            if switched:
                project.select_track(previous)
                track.visible = was_visible
            raise

    def set_on_state_changed(self, callback: Callable[[], None]) -> None:
        """设置状态变更回调

        Args:
            callback: 状态变更时调用的函数
        """
        self._on_state_changed = callback

    def execute(self, command: Command) -> None:
        """执行命令

        执行命令并将其加入撤销栈，清空重做栈。

        Args:
            command: 要执行的命令
        """
        # 执行命令
        before = self._track_id()
        command.execute()

        # 加入撤销栈
        self._undo_stack.append(_Entry(command, before, self._track_id()))

        # 清空重做栈（新操作后不能再重做之前的操作）
        self._redo_stack.clear()

        # 限制历史记录数量
        if len(self._undo_stack) > self._max_history:
            self._undo_stack.pop(0)

        # 触发状态变更回调
        self._notify_state_changed()

    def undo(self) -> Optional[str]:
        """撤销上一个命令

        Returns:
            撤销的命令描述，如果没有可撤销的命令则返回 None

        Raises:
            命令 undo 抛出的异常原样向上传递；此时命令放回撤销栈原位，
            栈与数据保持一致（事务式迁移）。
        """
        if not self._undo_stack:
            return None

        # 事务式迁移：暂存 → 执行 → 落位。执行失败时命令放回原栈，
        # 避免异常把命令"吞掉"导致栈与数据不一致。
        entry = self._undo_stack.pop()
        try:
            self._replay(entry, undo=True)
        except Exception:
            self._undo_stack.append(entry)
            self._notify_state_changed()
            raise

        # 加入重做栈
        self._redo_stack.append(entry)

        self._notify_state_changed()

        return entry.command.description

    def redo(self) -> Optional[str]:
        """重做下一个命令

        Returns:
            重做的命令描述，如果没有可重做的命令则返回 None

        Raises:
            命令 redo 抛出的异常原样向上传递；此时命令放回重做栈原位，
            栈与数据保持一致（事务式迁移）。
        """
        if not self._redo_stack:
            return None

        # 事务式迁移：暂存 → 执行 → 落位。执行失败时命令放回原栈，
        # 保留重做条目（例如 AI 打轴命令 redo 抛 ProjectDriftError 时，
        # 用户撤销该重做仍可回到 undo 态，而不是永久丢失该条目）。
        entry = self._redo_stack.pop()
        try:
            self._replay(entry, undo=False)
        except Exception:
            self._redo_stack.append(entry)
            self._notify_state_changed()
            raise

        # 加入撤销栈
        self._undo_stack.append(entry)

        self._notify_state_changed()

        return entry.command.description

    def can_undo(self) -> bool:
        """是否可以撤销"""
        return len(self._undo_stack) > 0

    def can_redo(self) -> bool:
        """是否可以重做"""
        return len(self._redo_stack) > 0

    def get_undo_description(self) -> Optional[str]:
        """获取下一个可撤销命令的描述"""
        if not self._undo_stack:
            return None
        return self._undo_stack[-1].command.description

    def get_redo_description(self) -> Optional[str]:
        """获取下一个可重做命令的描述"""
        if not self._redo_stack:
            return None
        return self._redo_stack[-1].command.description

    def clear(self) -> None:
        """清空所有历史记录"""
        self._undo_stack.clear()
        self._redo_stack.clear()

    def clear_redo_stack(self) -> None:
        """清空重做栈

        通常在项目切换或重要操作后调用。
        """
        self._redo_stack.clear()
        self._notify_state_changed()

    def get_undo_stack_size(self) -> int:
        """获取撤销栈大小"""
        return len(self._undo_stack)

    def get_redo_stack_size(self) -> int:
        """获取重做栈大小"""
        return len(self._redo_stack)

    def get_last_undone_command(self) -> Optional[Command]:
        """获取最近一次撤销的命令（位于重做栈顶）

        Returns:
            最近撤销的命令，如果没有则返回 None
        """
        return self._redo_stack[-1].command if self._redo_stack else None

    def get_last_redone_command(self) -> Optional[Command]:
        """获取最近一次重做的命令（位于撤销栈顶）

        Returns:
            最近重做的命令，如果没有则返回 None
        """
        return self._undo_stack[-1].command if self._undo_stack else None

    def get_undo_stack_descriptions(self, count: int = 10) -> List[str]:
        """获取撤销栈中最近命令的描述列表

        Args:
            count: 返回的最大数量

        Returns:
            命令描述列表（最新的在前）
        """
        return [entry.command.description for entry in reversed(self._undo_stack[-count:])]

    def execute_batch(self, commands: List[Command], description: str) -> None:
        """批量执行命令

        将多个命令包装为一个批量命令执行。

        Args:
            commands: 命令列表
            description: 批量操作描述
        """
        batch = BatchCommand(commands, description)
        self.execute(batch)

    def _notify_state_changed(self) -> None:
        """触发状态变更回调"""
        if self._on_state_changed:
            self._on_state_changed()
