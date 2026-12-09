from __future__ import annotations

from types import SimpleNamespace

import pytest

from strange_uta_game.frontend.editor.timing_interface import EditorInterface
from strange_uta_game.backend.application.commands.ui_extra_commands import (
    SingersSnapshotCommand,
)
from strange_uta_game.backend.domain import Project, Singer


class _FakeCommandManager:
    def __init__(self, command: object) -> None:
        self._command = command

    def get_last_undone_command(self) -> object:
        return self._command

    def get_last_redone_command(self) -> object:
        return self._command


class _FakeTimingService:
    def __init__(self, command: object) -> None:
        self.command_manager = _FakeCommandManager(command)
        self.position = SimpleNamespace(line_idx=0, char_idx=0)

    def can_undo(self) -> bool:
        return True

    def can_redo(self) -> bool:
        return True

    def undo(self) -> None:
        pass

    def redo(self) -> None:
        pass

    def get_current_position(self):
        return self.position


class _FakePreview:
    def set_focus_position(self, line_idx: int, char_idx: int) -> None:
        self.focus = (line_idx, char_idx)


@pytest.mark.parametrize("handler_name", ["_on_undo", "_on_redo"])
def test_non_structural_history_change_refreshes_preview(handler_name: str) -> None:
    calls: list[str] = []
    timing_service = _FakeTimingService(command=object())
    editor = SimpleNamespace(
        _timing_service=timing_service,
        preview=_FakePreview(),
        refresh_lyric_display=lambda: calls.append("preview"),
        _update_time_tags_display=lambda: calls.append("timeline"),
        _apply_checkpoint_position=lambda position: calls.append("checkpoint"),
        _update_status=lambda: calls.append("status"),
    )
    editor._sync_focus_from_timing_service = lambda: (
        EditorInterface._sync_focus_from_timing_service(editor)
    )

    getattr(EditorInterface, handler_name)(editor)

    assert calls == ["preview", "timeline", "checkpoint", "status"]
    assert editor.preview.focus == (0, 0)


@pytest.mark.parametrize("handler_name", ["_on_undo", "_on_redo"])
def test_singers_snapshot_history_change_refreshes_singer_page(
    handler_name: str,
) -> None:
    """演唱者快照命令撤销/重做后：重建检查点并通知演唱者管理页刷新。"""
    calls: list[str] = []
    store_calls: list[str] = []
    project = Project(singers=[Singer(name="A", color="#FF0000", is_default=True)])
    command = SingersSnapshotCommand(
        project,
        list(project.singers),
        list(project.singers),
        "test",
        before_sentences=[],
        after_sentences=[],
    )
    timing_service = _FakeTimingService(command=command)
    editor = SimpleNamespace(
        _timing_service=timing_service,
        preview=_FakePreview(),
        _store=SimpleNamespace(notify=lambda kind: store_calls.append(kind)),
        _reapply_global_offset=lambda: calls.append("offset"),
        _rebuild_checkpoints=lambda: calls.append("checkpoints"),
        refresh_lyric_display=lambda: calls.append("preview"),
        _update_time_tags_display=lambda: calls.append("timeline"),
        _apply_checkpoint_position=lambda position: calls.append("checkpoint"),
        _update_status=lambda: calls.append("status"),
    )
    editor._sync_focus_from_timing_service = lambda: (
        EditorInterface._sync_focus_from_timing_service(editor)
    )
    editor._refresh_after_singers_command = lambda: (
        EditorInterface._refresh_after_singers_command(editor)
    )

    getattr(EditorInterface, handler_name)(editor)

    assert calls == [
        "offset",
        "checkpoints",
        "preview",
        "timeline",
        "checkpoint",
        "status",
    ]
    assert store_calls == ["singers"]
    assert editor.preview.focus == (0, 0)


def test_sync_after_singers_changed_refreshes_editor() -> None:
    calls: list[str] = []
    editor = SimpleNamespace(
        _project=object(),
        _reapply_global_offset=lambda: calls.append("offset"),
        _rebuild_checkpoints=lambda: calls.append("checkpoints"),
        refresh_lyric_display=lambda: calls.append("preview"),
        _update_time_tags_display=lambda: calls.append("timeline"),
        _update_status=lambda: calls.append("status"),
        _update_line_info=lambda: calls.append("line"),
    )

    EditorInterface.sync_after_singers_changed(editor)

    assert calls == ["offset", "checkpoints", "preview", "timeline", "status", "line"]


def test_sync_after_singers_changed_without_project_is_noop() -> None:
    calls: list[str] = []
    editor = SimpleNamespace(
        _project=None,
        _reapply_global_offset=lambda: calls.append("offset"),
    )

    EditorInterface.sync_after_singers_changed(editor)

    assert calls == []
