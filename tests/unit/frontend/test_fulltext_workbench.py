"""全文本编辑工具栏、状态和主题切换的交互回归测试。"""

import pytest
from PyQt6.QtGui import QTextCursor

from strange_uta_game.backend.domain import Project, Sentence
from strange_uta_game.frontend.editor.fulltext_interface import RubyInterface
from strange_uta_game.frontend.settings.app_settings import AppSettings
from strange_uta_game.frontend.theme import ThemeMode, theme


@pytest.fixture
def editor(qtbot, monkeypatch, tmp_path):
    monkeypatch.setattr(AppSettings, "get_config_dir", staticmethod(lambda: tmp_path))
    settings = AppSettings()
    settings.set("fulltext_editor.font_size", 18)
    settings.set("fulltext_editor.show_ch_width", True)
    settings.save()

    page = RubyInterface()
    qtbot.addWidget(page)
    page.set_project(Project(sentences=[Sentence.from_text("朝の駅", "a")]))
    page.resize(960, 690)
    page.show()
    qtbot.waitExposed(page)
    return page


def test_guide_preserves_edits_and_undo_clears_pending_state(editor):
    edit = editor.text_edit
    assert edit.font().pointSize() == editor.spin_font.value() == 18
    original = edit.toPlainText()
    assert not editor._pending_label.isVisible()
    edit.insertPlainText("【澪】")
    editor.btn_format.click()
    assert editor._format_card.isVisible() and editor._pending_label.isVisible()
    assert edit.toPlainText() == "【澪】" + original
    editor.btn_format.click()
    edit.undo()
    assert edit.toPlainText() == original
    assert editor._pending_label.isHidden() and not editor.is_dirty()


def test_width_gutter_follows_viewport_and_can_be_hidden(editor, qtbot):
    edit = editor.text_edit
    rows = ["星" * 140] + ["朝の駅"] * 110
    edit.setPlainText("\n".join(rows))
    edit.moveCursor(QTextCursor.MoveOperation.End)
    left, right = edit._line_number_area, edit._line_info_area
    qtbot.waitUntil(lambda: edit.verticalScrollBar().isVisible())
    viewport = edit.viewport().geometry()
    assert left.geometry().right() + 1 == viewport.left()
    assert right.x() == viewport.right() + 1
    assert right.height() == left.height() == viewport.height()
    assert "111" in editor._position.text()
    editor.switch_ch_width.setChecked(False)
    assert right.isHidden()
    assert edit.viewport().width() > viewport.width()
    editor.switch_ch_width.setChecked(True)
    assert right.isVisible()
    assert edit.toPlainText() == "\n".join(rows)


def test_ruby_buttons_distinguish_checkpoint_modes(editor, monkeypatch):
    calls = []
    monkeypatch.setattr(
        editor,
        "_on_auto_analyze_all",
        lambda update_checkpoints: calls.append(update_checkpoints),
    )
    editor.btn_auto_all.click()
    editor.btn_auto_all_no_cp.click()
    assert calls == [True, False]


def test_highlights_stay_aligned_after_non_bmp_characters(editor):
    edit = editor.text_edit
    edit.setPlainText("🌙【澪】[T]星[>T]")
    editor._highlighter.rehighlight()
    colors = {
        (span.start, span.length): span.format.foreground().color()
        for span in edit.document().firstBlock().layout().formats()
    }
    assert colors[2, 3] == theme.syntax_singer
    assert colors[5, 3] == theme.syntax_timestamp
    assert colors[9, 4] == theme.syntax_timestamp_end


def test_theme_change_preserves_current_search_and_unsaved_text(editor, qtbot):
    original = theme.mode
    edit = editor.text_edit
    edit.insertPlainText("星")
    text = edit.toPlainText()
    editor.btn_find.click()
    dialog = editor._find_dialog
    try:
        dialog._search_input.setText("の")
        dialog._btn_next.click()
        assert edit.textCursor().selectedText() == "の"
        old_color = theme.editor_search_active
        theme.mode = ThemeMode.LIGHT if theme.is_dark else ThemeMode.DARK
        assert theme.editor_search_active != old_color
        assert not dialog._debounce_timer.isActive()
        match = editor._find_highlights[0]
        assert match.format.background().color() == theme.editor_search_active
        assert match.cursor.selectedText() == "の"
        assert edit.toPlainText() == text and editor._pending_label.isVisible()
        edit.insertPlainText("のの")
        qtbot.waitUntil(lambda: len(editor._find_highlights) == 2)
    finally:
        dialog.close()
        theme.mode = original
