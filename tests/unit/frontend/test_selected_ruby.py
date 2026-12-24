"""所选字符注音的范围选择。"""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from strange_uta_game.backend.domain import Sentence
from strange_uta_game.frontend.editor import timing_interface


@pytest.mark.parametrize("update_checkpoints", [True, False])
@pytest.mark.parametrize("choice", [0, 1, 2, -1])
def test_selection_prompts_once_before_analysis(monkeypatch, update_checkpoints, choice):
    prompt = Mock(return_value=choice)
    monkeypatch.setattr(timing_interface, "message_choice", prompt)

    class Editor:
        tr = staticmethod(str)
        _choose_ruby_scope = timing_interface.EditorInterface._choose_ruby_scope
        _on_analyze_rubies_selected = timing_interface.EditorInterface._on_analyze_rubies_selected
        _collect_selected_char_ranges = timing_interface.EditorInterface._collect_selected_char_ranges
        _preview_has_extended_selection = staticmethod(lambda: False)

    editor = Editor()
    editor._project = SimpleNamespace(sentences=[Sentence.from_text("桜花", "s1")])
    editor._current_line_idx = 0
    editor.preview = SimpleNamespace(
        is_multi_line_selection=lambda: False, _current_char_idx=0,
        _focus_line_idx=0, _focus_char_idx=0, _focus_char_range_end=1,
    )
    submit = editor._analyze_rubies_specs_async = Mock()
    if update_checkpoints:
        editor._on_analyze_rubies_selected()
    else:
        timing_interface.EditorInterface._on_analyze_rubies_selected_no_cp(editor)

    prompt.assert_called_once()
    assert prompt.call_args.kwargs["default"] == 1
    if choice in (2, -1):
        submit.assert_not_called()
    else:
        submit.assert_called_once()
        assert submit.call_args.args[0] == [(0, {0, 1})]
        assert submit.call_args.kwargs == {
            "only_noruby": choice == 1, "update_checkpoints": update_checkpoints,
        }
