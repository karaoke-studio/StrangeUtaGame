"""打轴界面的选区、连词与批量匹配使用歌词字符下标。"""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from strange_uta_game.backend.domain import Project, Sentence
from strange_uta_game.frontend.editor.timing import dialogs
from strange_uta_game.frontend.editor.timing.bulk_change_dialog import BulkChangeDialog
from strange_uta_game.frontend.editor.timing_interface import EditorInterface


@pytest.mark.parametrize("start,end", [(1, 2), (2, 1), (-1, -1)])
def test_bulk_selection_and_linked_word(qapp, monkeypatch, start, end):
    project = Project()
    line = Sentence.from_text("ɛ̃t͡ʃ👩‍🎤Zt͡ʃ👩‍🎤", "s1")
    project.sentences = [line]
    line.characters[1].linked_to_next = True
    editor = SimpleNamespace(
        tr=str,
        _project=project,
        _collapse_extended_selection_for_action=Mock(),
        _open_bulk_change_dialog=Mock(),
        preview=SimpleNamespace(
            is_multi_line_selection=lambda: False,
            _current_line_idx=0,
            _current_char_idx=2,
            _focus_line_idx=0 if start >= 0 else -1,
            _focus_char_idx=start,
            _focus_char_range_end=end,
        ),
    )
    EditorInterface._on_bulk_change(editor)
    args = editor._open_bulk_change_dialog.call_args.kwargs
    assert args["initial_word"] == "t͡ʃ👩‍🎤"
    monkeypatch.setattr(dialogs, "_save_ruby_split_mode", Mock())
    dialog = BulkChangeDialog(project, **args)
    try:
        assert len(dialog._char_rows) == 2
        dialog.chk_register.setChecked(False)
        dialog.edit_new_chars.setText("AB")
        dialog._on_execute()
        assert line.text == "ɛ̃ABZAB"
    finally:
        dialog.close()


@pytest.mark.parametrize("word", ["ɛ", "ʃ", "👩", "🎤"])
def test_bulk_skips_partial_characters(word):
    line = Sentence.from_text("ɛ̃t͡ʃ👩‍🎤" + word, "s1")
    dialog = SimpleNamespace(_project=SimpleNamespace(sentences=[line]))
    assert list(BulkChangeDialog._iter_matches(dialog, word)) == [(line, 3, 1)]


def test_line_and_guide_previews_keep_last_visible_character(qapp):
    from strange_uta_game.frontend.editor.timing.auto_guide_dialog import (
        _candidate_location_text,
    )

    prefix = "A" * 29 + "👩‍🎤"
    line = Sentence.from_text(prefix + "Z", "s1")
    project = SimpleNamespace(sentences=[line])
    candidate = SimpleNamespace(sentence_idx=0, char_idx=30, target=line.characters[30])
    assert prefix + "..." in _candidate_location_text(project, candidate)
    editor = SimpleNamespace(
        _project=project,
        _current_line_idx=0,
        preview=SimpleNamespace(_current_char_idx=30),
        _preview_has_extended_selection=lambda: False,
        lbl_line_info=Mock(),
        tr=str,
    )
    EditorInterface._update_line_info(editor)
    assert prefix + "..." in editor.lbl_line_info.setText.call_args.args[0]
