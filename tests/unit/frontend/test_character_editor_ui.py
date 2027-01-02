"""Interaction and layout contracts for the shared character editors."""

import pytest
from PyQt6.QtCore import QPoint, Qt
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QDialog, QLabel, QVBoxLayout

from strange_uta_game.backend.domain import Project, Sentence
from strange_uta_game.frontend.editor.timing import dialogs
from strange_uta_game.frontend.editor.timing import dict_candidate_dialog as candidates
from strange_uta_game.frontend.editor.timing.bulk_change_dialog import BulkChangeDialog
from strange_uta_game.frontend.editor.timing.editor_title_bar import EditorTitleBar
from strange_uta_game.frontend.editor.timing.ruby_popup import RubyEditPopup


@pytest.fixture(autouse=True)
def _isolated_split_mode(monkeypatch):
    monkeypatch.setattr(dialogs, "_get_ruby_split_mode", lambda: "mora")
    monkeypatch.setattr(dialogs, "_save_ruby_split_mode", lambda *args: None)


def _show(qtbot, dialog):
    qtbot.addWidget(dialog)
    dialog.show()
    dialog.activateWindow()
    qtbot.waitUntil(dialog.isActiveWindow)
    return dialog


def test_caption_tracks_window_title_and_close_rejects(qtbot):
    dialog = QDialog()
    body = QVBoxLayout(dialog)
    bar = EditorTitleBar(dialog, "关闭")
    body.setMenuBar(bar)
    dialog.setWindowTitle("修改所选字符")
    _show(qtbot, dialog)
    assert bar.title.text() == dialog.windowTitle()
    assert bar.geometry().top() == 0
    assert bar.width() == dialog.width()
    assert bar.close_button.accessibleName() == "关闭"
    with qtbot.waitSignal(dialog.rejected):
        qtbot.mouseClick(bar.close_button, Qt.MouseButton.LeftButton)


def test_title_action_switches_modes_without_a_second_body_title(qtbot):
    sentence = Sentence.from_text("星空", "s")
    dialog = _show(qtbot, dialogs.ModifyCharacterDialog(sentence, 0, 1))
    titles = [
        label
        for label in dialog.findChildren(QLabel)
        if label.text() == dialog.windowTitle()
    ]
    bar = dialog._title_bar
    assert titles == ([bar.title] if bar else [])
    if bar:
        assert bar.isAncestorOf(dialog.btn_switch_bulk)
    dialog._char_rows[0][1].setText("ほし")
    dialog.chk_register.setChecked(True)
    qtbot.mouseClick(dialog.btn_switch_bulk, Qt.MouseButton.LeftButton)
    assert dialog.switch_to_bulk_requested()
    state = dialog.get_switch_state()
    bulk = _show(
        qtbot,
        BulkChangeDialog(
            Project(sentences=[sentence]), initial_word="星空", initial_state=state
        ),
    )
    assert bulk.get_switch_state() == state
    qtbot.mouseClick(bulk.btn_switch_normal, Qt.MouseButton.LeftButton)
    assert bulk.switch_to_normal_requested()
    assert sentence.characters[0].ruby is None


def test_short_and_long_selections_share_a_top_aligned_grid(qtbot):
    sentence = Sentence.from_text("星空" * 20, "s")
    short = _show(qtbot, dialogs.ModifyCharacterDialog(sentence, 0, 0))
    long = _show(qtbot, dialogs.ModifyCharacterDialog(sentence, 0, 39))

    assert short.height() < long.height()
    assert short._rows_scroll.verticalScrollBar().maximum() == 0
    assert not short.btn_toggle_linked.isVisible()
    assert long._original.text() != sentence.text
    assert long.edit_new_chars.text() == sentence.text
    assert long._rows_scroll.verticalScrollBar().maximum() > 0
    assert not long._rows_scroll.isAncestorOf(long.btn_exec)

    short.resize(short.width(), long.height())
    qtbot.waitUntil(lambda: short._rows_container.height() > 100)
    assert short._char_rows[0][1].mapTo(short._rows_container, QPoint()).y() < 8
    assert short.chk_register.width() >= short.chk_register.sizeHint().width()


def test_clicking_the_preview_and_tabbing_keep_the_edited_glyph_visible(qtbot):
    sentence = Sentence.from_text("星空" * 20, "s")
    dialog = _show(qtbot, dialogs.ModifyCharacterDialog(sentence, 0, 39))
    strip = dialog._preview.strip
    ruby = dialog._char_rows[-1][1]
    ruby.setText("そら")
    ruby.setFocus()
    qtbot.waitUntil(lambda: strip.active == 39)
    assert strip.x() < 0
    assert dialog._rows_scroll.verticalScrollBar().value() > 0
    viewport = dialog._rows_scroll.viewport()
    assert viewport.rect().contains(ruby.mapTo(viewport, ruby.rect().bottomLeft()))

    cell = strip._cells[-2][0]
    QTest.mouseClick(strip, Qt.MouseButton.LeftButton, pos=cell.center())
    assert dialog.focusWidget() is dialog._char_rows[-2][1]
    QTest.keyClick(dialog.focusWidget(), Qt.Key.Key_Tab)
    assert dialog.focusWidget() is dialog._char_rows[-2][2]
    assert strip.active == 38


def test_classic_focus_zero_checkpoints_and_return(qtbot):
    sentence = Sentence.from_text("星空", "s")
    sentence.characters[0].linked_to_next = True
    dialog = _show(qtbot, dialogs.CharEditDialog(sentence, 1))
    _, ruby, count, _ = dialog._char_rows[1]
    assert dialog.focusWidget() is ruby

    dialog._radio_direct.setChecked(True)
    count.setText("0")
    ruby.setText("ぞ,ら")
    assert dialog._preview.strip._cells[1][2] == "ぞ·ら"
    dialog.btn_toggle_linked.click()
    assert not any(row[3].isChecked() for row in dialog._char_rows)
    assert not any(cell[3] for cell in dialog._preview.strip._cells)
    dialog.btn_toggle_linked.click()
    assert [cell[3] for cell in dialog._preview.strip._cells] == [True, False]

    QTest.keyClick(ruby, Qt.Key.Key_Return)
    assert dialog.result() == QDialog.DialogCode.Accepted
    assert sentence.characters[1].check_count == 0
    assert sentence.characters[1].ruby.text == "ぞら"


def test_narrow_editor_reserves_space_for_translated_warnings(qtbot):
    sentence = Sentence.from_text("星空", "s")
    dialog = _show(qtbot, dialogs.ModifyCharacterDialog(sentence, 0, 1))
    dialog.resize(dialog.minimumWidth(), dialog.height())
    dialog._warning.setText("文字数変更でタイムタグが消えます" * 2)
    dialog.edit_new_chars.setText("星空列車")
    qtbot.waitUntil(
        lambda: dialog._warning.width() >= dialog._warning.sizeHint().width()
    )
    assert dialog.chk_register.width() >= dialog.chk_register.sizeHint().width()
    assert not dialog._stats.isVisible()


def test_bulk_refill_warning_and_no_matches(qtbot):
    sentence = Sentence.from_text("星空星空", "s")
    dialog = _show(qtbot, BulkChangeDialog(Project(sentences=[sentence])))
    assert not dialog.btn_exec.isEnabled()
    assert not dialog.btn_query.isEnabled()
    assert dialog._empty.isVisible()
    initial_height = dialog.height()

    dialog.edit_word.setText("星")
    dialog.edit_word.setText("星空")
    assert dialog.edit_new_chars.text() == "星空"
    assert dialog._match_count == 2
    assert dialog.btn_exec.isEnabled()
    assert dialog.height() > initial_height
    assert not dialog._warning.isVisible()

    dialog.edit_new_chars.setText("朝")
    assert dialog._warning.isVisible()
    dialog.edit_word.setText("朝日")
    assert dialog.edit_new_chars.text() == "朝"
    assert not dialog.btn_exec.isEnabled()
    dialog.edit_word.setText("星空")
    dialog.edit_new_chars.setText("朝日")
    assert not dialog._warning.isVisible()
    dialog.btn_exec.click()
    assert sentence.text == "朝日朝日"
    assert dialog.isVisible()
    assert not dialog.btn_exec.isEnabled()


def test_bulk_preserves_edited_reading_and_graphemes(qtbot):
    sentence = Sentence.from_text("ɛ̃t͡ʃ", "s")
    dialog = _show(
        qtbot, BulkChangeDialog(Project(sentences=[sentence]), initial_word="ɛ̃")
    )
    ruby = dialog._char_rows[0][1]
    QTest.keyClicks(ruby, "edited")
    dialog.edit_word.setText("t͡ʃ")
    assert dialog.edit_new_chars.text() == "ɛ̃"
    assert len(dialog._char_rows) == 1
    assert not dialog._warning.isVisible()
    dialog.edit_new_chars.setText("ɛ̃t͡ʃ")
    assert dialog._char_rows[0][1] is ruby
    assert ruby.text() == "edited"
    assert dialog._warning.isVisible()
    QTest.keyClick(dialog.edit_new_chars, Qt.Key.Key_Escape)
    assert dialog.result() == QDialog.DialogCode.Rejected
    assert sentence.text == "ɛ̃t͡ʃ"


def test_dictionary_preview_is_the_exact_draft_to_be_applied(qtbot, monkeypatch):
    entries = [
        {"word": "星空", "reading": "{星||ほし}{空||ぞら}"},
        {"word": "星空", "reading": "{星空||ほ|し,ぞ|ら}"},
        {"word": "星空", "reading": "{海||う|み}"},
    ]
    monkeypatch.setattr(candidates, "query_dict_candidates", lambda _: entries)
    picker = _show(qtbot, candidates.DictCandidateDialog("星空"))
    assert picker.btn_apply.isEnabled()
    picker._table.selectRow(2)
    assert not picker.btn_apply.isEnabled()
    assert picker._invalid.isVisible()
    picker._table.selectRow(1)
    picker.btn_apply.click()
    entry = picker.get_selected_entry()
    assert entry == entries[1]

    sentence = Sentence.from_text("朝", "s")
    dialog = _show(qtbot, dialogs.ModifyCharacterDialog(sentence, 0, 0))
    assert candidates.apply_entry_to_dialog_rows(dialog, **entry)
    assert dialog._radio_direct.isChecked()
    assert dialog._preview.strip._cells == picker._preview.strip._cells
    assert dialog._char_rows[0][3].isChecked()
    assert dialog._char_rows[1][2].text() == "2"
    assert sentence.text == "朝"


def test_dictionary_empty_state_is_not_a_blank_table(qtbot, monkeypatch):
    monkeypatch.setattr(candidates, "query_dict_candidates", lambda _: [])
    picker = _show(qtbot, candidates.DictCandidateDialog("星空"))
    assert picker._empty_label.isVisible()
    assert not picker._table.isVisible()
    assert not picker._preview.isVisible()
    assert not picker.btn_apply.isEnabled()
    assert not picker.btn_delete.isEnabled()


def test_floating_editor_keeps_the_literal_glyph_and_link_state(qtbot):
    sentence = Sentence.from_text("ɛ̃t͡ʃ", "s")
    popup = RubyEditPopup(sentence.characters[0], can_link_next=True)
    qtbot.addWidget(popup)
    assert popup._glyph.text() == "ɛ̃"
    assert popup._glyph.textFormat() == Qt.TextFormat.PlainText
    popup.btn_link_next.click()
    assert popup.btn_link_next.isChecked()
    assert not sentence.characters[0].linked_to_next
