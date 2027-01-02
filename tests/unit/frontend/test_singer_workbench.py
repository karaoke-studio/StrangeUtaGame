"""Regression tests for selection and palette previews in singer tools."""

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QColor
from PyQt6.QtTest import QSignalSpy, QTest

from strange_uta_game.backend.domain import Project, Sentence, Singer
from strange_uta_game.frontend.editor.timing.dialogs import (
    ApplySingerDialog,
    SetSingerByLineDialog,
)
from strange_uta_game.frontend.singer.singer_interface import (
    SingerEditDialog,
    SingerManagerInterface,
)


def _project():
    return Project(
        singers=[
            Singer(id="a", name="A", color="#4488cc", is_default=True),
            Singer(id="b", name="B", color="#aa5522", group="Vocal"),
            Singer(id="c", name="C", color="#2288aa", group="Other"),
        ],
        sentences=[Sentence.from_text(text, "a") for text in ("One", "Two", "Three")],
    )


def test_hidden_selection_stays_visible_in_summary_and_can_be_cleared(qtbot):
    page = SingerManagerInterface()
    qtbot.addWidget(page)
    page.set_project(_project())
    page.list_singers.item(0).setSelected(True)
    page.list_singers.item(1).setSelected(True)
    page.line_search.setText("B")
    assert page._get_selected_singer_ids() == ["a", "b"]
    assert not page._hidden_count.isHidden()
    assert "1" in page._hidden_count.text()
    assert not page.btn_edit.isEnabled() and not page.btn_top.isEnabled()
    assert page.list_singers.item(0).isSelected()
    page.line_search.clear()
    assert len(page.list_singers.selectedItems()) == 2
    page.combo_group_filter.setCurrentIndex(page.combo_group_filter.findData("Vocal"))
    qtbot.waitUntil(lambda: page.list_singers.count() == 1)
    assert not page.list_singers.item(0).flags() & Qt.ItemFlag.ItemIsDragEnabled
    page._clear_button.click()
    assert page._get_selected_singer_ids() == []
    assert page._hidden_count.isHidden() and not page.btn_delete.isEnabled()


def test_single_and_split_preview_follow_color_and_mode_changes(qtbot):
    singers = _project().singers
    dialog = SingerEditDialog(existing_singers=singers)
    qtbot.addWidget(dialog)
    dialog.show()
    dialog._rb_split.setChecked(True)
    dialog._set_active_split_idx(1)
    dialog._on_used_color_clicked(singers[1].color)
    preview = dialog._lbl_split_preview.grab().toImage()
    assert preview.pixelColor(10, preview.height() - 10) == QColor(singers[1].color)
    dialog._set_active_split_idx(0)
    dialog._on_used_color_clicked(singers[2].color)
    dialog._rb_solid.setChecked(True)
    preview = dialog._lbl_split_preview.grab().toImage()
    assert preview.pixelColor(10, preview.height() - 10) == QColor(singers[2].color)
    assert dialog.get_data()["color"] == singers[2].color


def test_assignment_uses_visible_target_and_does_not_close_after_apply(qtbot):
    project = _project()
    dialog = SetSingerByLineDialog(project.sentences, project.singers)
    qtbot.addWidget(dialog)
    dialog.show()
    results = QSignalSpy(dialog.apply_requested)
    dialog._toggle_row(1)
    dialog._select_range(2)
    dialog.singer_list.setCurrentRow(1)
    assert dialog.btn_apply.isEnabled()
    group = dialog.singer_group_filter
    group.setCurrentIndex(group.findData("Other"))
    assert not dialog.btn_apply.isEnabled()
    view = dialog.singer_list
    point = view.visualItemRect(view.item(2)).center()
    QTest.mouseClick(view.viewport(), Qt.MouseButton.LeftButton, pos=point)
    QTest.mouseDClick(view.viewport(), Qt.MouseButton.LeftButton, pos=point)
    assert len(results) == 1
    assert results[0][0] == {1: "c", 2: "c"}
    assert dialog.isVisible() and not dialog.btn_apply.isEnabled()
    assert dialog.table.item(1, 3).text() == "C"
    assert not dialog.table.item(1, 3).icon().isNull()
    assert all(not dialog._get_checkbox(row).isChecked() for row in range(3))


def test_filtered_single_assignment_does_not_apply_an_invisible_singer(qtbot):
    singers = _project().singers
    dialog = ApplySingerDialog("Selection", singers[:1], singers)
    qtbot.addWidget(dialog)
    dialog.list_singers.setCurrentRow(0)
    assert dialog.get_selected_singer_id() == "a"
    dialog.edit_filter.setText("B")
    assert not dialog.btn_apply.isEnabled()
    dialog.list_singers.setCurrentRow(1)
    with qtbot.waitSignal(dialog.apply_requested) as result:
        dialog.btn_apply.click()
    assert result.args == ["b"]


def test_both_add_buttons_open_the_same_editor(qtbot, monkeypatch):
    opened = []
    monkeypatch.setattr(SingerEditDialog, "exec", lambda dialog: opened.append(dialog))
    page = SingerManagerInterface()
    qtbot.addWidget(page)
    page.set_project(_project())
    page.btn_add.click()
    page.btn_add_bottom.click()
    assert len(opened) == 2
    assert all(dialog._singer is None for dialog in opened)
