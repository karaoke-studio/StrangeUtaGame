"""Ctrl+Home / Ctrl+End: jump to the first / last line that has lyrics."""

from __future__ import annotations

import sys
from types import SimpleNamespace

import pytest

from strange_uta_game.backend.domain import Character, Project, Sentence, Singer
from strange_uta_game.frontend.editor.timing.karaoke_preview import KaraokePreview
from strange_uta_game.frontend.editor.timing_interface import EditorInterface
from strange_uta_game.frontend.settings.app_settings import AppSettings
from strange_uta_game.frontend.settings.sub_interfaces.shortcut import (
    ShortcutSubInterface,
)

from .test_timing_shortcut_map import _build, _shipped_shortcuts

_APP_HOLDER = []


@pytest.fixture(scope="module")
def qapp():
    from PyQt6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    _APP_HOLDER.append(app)
    yield app


def _project(lines: list[str]) -> Project:
    project = Project()
    project.singers.clear()
    singer = Singer(name="Default", is_default=True)
    project.singers.append(singer)
    for text in lines:
        chars = [Character(char=ch, singer_id=singer.id) for ch in text]
        if chars:
            chars[-1].is_sentence_end = True
        project.add_sentence(Sentence(singer_id=singer.id, characters=chars))
    return project


class _FakeTiming:
    def __init__(self) -> None:
        self.moves = []
        self._pos = SimpleNamespace(line_idx=0, char_idx=0, checkpoint_idx=0)

    def move_to_checkpoint(self, line, char, cp, prefer_backward=False):
        self.moves.append((line, char, cp, prefer_backward))
        self._pos = SimpleNamespace(line_idx=line, char_idx=char, checkpoint_idx=cp)

    def get_current_position(self):
        return self._pos


def _editor(qapp, lines: list[str], focus: tuple[int, int]):
    project = _project(lines)
    preview = KaraokePreview()
    preview.resize(800, 500)
    preview.set_project(project)
    preview._focus_line_idx, preview._focus_char_idx = focus
    validated = []
    editor = SimpleNamespace(
        _project=project,
        _timing_service=_FakeTiming(),
        preview=preview,
        _current_line_idx=focus[0],
        _suppress_cp_cursor_move=False,
        _validate_line_timestamps=validated.append,
        _update_line_info=lambda: None,
        _update_time_tags_display=lambda: None,
        _update_status=lambda: None,
        validated=validated,
    )
    editor._move_focus_to_line = lambda *args: EditorInterface._move_focus_to_line(editor, *args)
    editor._on_nav_edge = lambda delta: EditorInterface._on_nav_edge(editor, delta)
    editor._on_nav_line = lambda delta: EditorInterface._on_nav_line(editor, delta)
    return editor


def _focus(editor):
    return editor.preview._focus_line_idx, editor.preview._focus_char_idx


def test_jumps_skip_blank_lines_and_land_on_first_and_last_char(qapp):
    editor = _editor(qapp, ["", "abc", "de", "fghi", "", ""], focus=(2, 1))

    EditorInterface._execute_action(editor, "nav_last_line", 0)
    assert _focus(editor) == (3, 3)
    assert editor._current_line_idx == 3
    assert editor.preview._current_line_idx == 3
    assert editor._timing_service.moves[-1] == (3, 3, 0, True)
    assert editor.preview._scroll_center_line == 3.0
    assert editor.validated == [2]  # the line being left is checked, as with ↑↓

    EditorInterface._execute_action(editor, "nav_first_line", 0)
    assert _focus(editor) == (1, 0)
    assert editor.preview._scroll_center_line == 1.0
    assert editor.validated == [2, 3]


def test_jump_when_already_there_does_not_validate_again(qapp):
    editor = _editor(qapp, ["abc", "de"], focus=(0, 2))
    editor._on_nav_edge(-1)
    assert _focus(editor) == (0, 0)
    assert editor.validated == []


def test_jump_leaves_ctrl_selection_and_ignores_projects_without_lyrics(qapp):
    editor = _editor(qapp, ["abc", "de", "f"], focus=(1, 0))
    editor.preview._ext_selection_chars = {(0, 1), (2, 0)}
    editor._on_nav_edge(1)
    assert editor.preview._ext_selection_chars is None
    assert _focus(editor) == (2, 0)

    empty = _editor(qapp, ["", ""], focus=(0, 0))
    empty._on_nav_edge(1)
    empty._on_nav_edge(-1)
    assert empty._timing_service.moves == []


def test_line_navigation_still_keeps_the_char_column(qapp):
    editor = _editor(qapp, ["abcd", "", "ef"], focus=(0, 3))
    editor._on_nav_line(1)
    assert _focus(editor) == (2, 1)  # blank line skipped, column clamped


def test_default_keys_agree_everywhere_and_map_in_both_modes(tmp_path):
    rows = {row[0]: row for row in ShortcutSubInterface._SHORTCUT_ACTIONS}
    shipped = _shipped_shortcuts()
    expected = {"nav_first_line": "CTRL+HOME:short", "nav_last_line": "CTRL+END:short"}
    for action, value in expected.items():
        assert rows[action][4] == rows[action][5] == value
        assert rows[action][6] == "both"
        for mode in ("timing_mode", "edit_mode"):
            assert shipped[mode][action] == value
            assert AppSettings.DEFAULT_SETTINGS["shortcuts"][mode][action] == value
    settings = AppSettings(config_path=str(tmp_path / "config.json"))
    for mode in ("timing_mode", "edit_mode"):
        short, _, _, _ = _build(settings, mode)
        first, last = ("UP", "DOWN") if sys.platform == "darwin" else ("HOME", "END")
        assert short[f"CTRL+{first}"] == "nav_first_line"
        assert short[f"CTRL+{last}"] == "nav_last_line"
    groups = [action for _title, action in ShortcutSubInterface._SHORTCUT_GROUPS]
    order = [row[0] for row in ShortcutSubInterface._SHORTCUT_ACTIONS if len(row) == 10]
    nav = order.index("nav_prev_line")
    assert order[nav:nav + 4] == ["nav_prev_line", "nav_next_line", "nav_first_line", "nav_last_line"]
    assert "nav_prev_line" in groups
