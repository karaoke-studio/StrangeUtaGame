"""选项弹窗的提交、取消和默认操作。"""

import pytest
from PyQt6.QtCore import Qt
from PyQt6.QtTest import QSignalSpy, QTest
from qfluentwidgets import FluentIcon

from strange_uta_game.frontend.editor.timing.dialogs import (
    SeparateSymbolTimestampDialog,
)
from strange_uta_game.frontend.settings import cards, font_picker_dialog
from strange_uta_game.frontend.settings.app_settings import AppSettings
from strange_uta_game.updater.manifest import LatestRelease
from strange_uta_game.updater.ui.source_order_dialog import SourceOrderDialog
from strange_uta_game.updater.ui.update_dialog import (
    UpdateAvailableDialog,
    UpdateCheckErrorDialog,
)


@pytest.mark.parametrize("as_list", [True, False])
def test_checklist_changes_reach_the_card_only_after_accept(
    qtbot, monkeypatch, as_list
):
    kind = cards.MultiCheckSettingCard if as_list else cards.MultiBoolSettingCard
    options = [("a", "A"), ("b", "B"), ("c", "C")]
    card = kind(FluentIcon.EDIT, "Options", "Select types", options)
    qtbot.addWidget(card)
    changes = QSignalSpy(card.selection_changed)
    if as_list:
        card.setSelectedValues(["a"])
    else:
        card.setValues({"a": True, "b": False, "c": False})

    def choose(dialog):
        assert dialog.windowTitle() == card.titleLabel.text()
        assert dialog.boxes["a"].isChecked()
        assert not dialog.boxes["b"].isChecked()
        dialog.boxes["b"].click()
        (dialog.yesButton if accept else dialog.cancelButton).click()
        return dialog.result()

    monkeypatch.setattr(cards._ChecklistDialog, "exec", choose)
    accept = False
    card.btn.click()
    assert len(changes) == 0
    accept = True
    card.btn.click()
    expected = ["a", "b"] if as_list else {"a": True, "b": True, "c": False}
    assert len(changes) == 1 and changes[0][0] == expected


def test_font_picker_cannot_apply_a_filtered_out_family(qtbot, monkeypatch):
    entries = [
        ("Arial", "Arial", "arial"),
        ("Yu Gothic", "游ゴシック", "yu gothic 游ゴシック"),
    ]
    monkeypatch.setattr(font_picker_dialog, "font_picker_entries", lambda: entries)
    dialog = font_picker_dialog.FontPickerDialog("Arial")
    qtbot.addWidget(dialog)
    dialog.show()
    dialog.searchEdit.setText("游")
    assert dialog.listWidget.count() == 1
    assert not dialog.yesButton.isEnabled()
    dialog.listWidget.setCurrentRow(0)
    assert dialog.yesButton.isEnabled()
    with qtbot.waitSignal(dialog.accepted):
        dialog.yesButton.click()
    assert dialog.selected_family() == "Yu Gothic"


def test_symbol_details_and_help_leave_user_options_intact(
    qtbot, tmp_path, monkeypatch
):
    monkeypatch.setattr(AppSettings, "get_config_dir", staticmethod(lambda: tmp_path))
    dialog = SeparateSymbolTimestampDialog()
    qtbot.addWidget(dialog)
    dialog.show()
    dialog.spin_pre_comp.setValue(320)
    dialog.spin_post_comp.setValue(180)
    dialog._deselect_all()
    row = dialog._group_rows["parentheses"]
    row._detail_btn.click()
    box = next(iter(row._child_checkboxes.values()))
    box.click()
    chosen = dialog.get_symbol_chars()
    assert len(chosen) == 1
    dialog.btn_help.click()
    assert dialog.help_card.isVisible()
    row._detail_btn.click()
    assert not row._child_container.isVisible()
    assert dialog.get_symbol_chars() == chosen
    assert (dialog.get_pre_comp_ms(), dialog.get_post_comp_ms()) == (320, 180)
    QTest.keyClick(dialog, Qt.Key.Key_Escape)
    assert not dialog.was_apply_clicked()


@pytest.mark.parametrize("accept", [True, False])
def test_update_source_order_commits_only_on_accept(qtbot, accept):
    dialog = SourceOrderDialog([])
    qtbot.addWidget(dialog)
    initial = dialog.order.copy()
    dialog.list_widget.setCurrentRow(0)
    dialog.btn_down.click()
    (dialog.yesButton if accept else dialog.cancelButton).click()
    expected = [initial[1], initial[0], *initial[2:]] if accept else initial
    assert dialog.order == expected


@pytest.mark.parametrize(
    ("action", "choice"),
    [
        ("yesButton", "update"),
        ("skip_btn", "skip"),
        ("cancelButton", "later"),
        (None, "later"),
    ],
)
def test_update_prompt_reports_choice_before_finishing(qtbot, action, choice):
    release = LatestRelease("v2", "2", "", "Sample", "", False, "")
    dialog = UpdateAvailableDialog(release, "1")
    qtbot.addWidget(dialog)
    results = []
    dialog.finished.connect(lambda _: results.append(dialog.user_choice))
    dialog.show()
    if action is None:
        dialog.close()
    else:
        getattr(dialog, action).click()
    assert results == [choice]


def test_update_failure_keeps_details_copyable(qtbot):
    dialog = UpdateCheckErrorDialog(
        "Unavailable", [("test", "example.invalid", "Timeout")]
    )
    qtbot.addWidget(dialog)
    assert dialog.cancelButton.isHidden()
    assert (
        dialog.contentLabel.textInteractionFlags()
        & Qt.TextInteractionFlag.TextSelectableByMouse
    )
    assert "Timeout" in dialog.contentLabel.toPlainText()
