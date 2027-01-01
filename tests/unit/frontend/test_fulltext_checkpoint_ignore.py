"""全文本快捷入口与 AutoCheck 共用忽略类型，编辑设置不自动应用歌词。"""

from unittest.mock import patch

import pytest
from PyQt6.QtWidgets import QLineEdit
from qfluentwidgets import PrimaryPushButton, TransparentPushButton

from strange_uta_game.backend.domain import Project, Ruby, RubyPart, Sentence
from strange_uta_game.backend.infrastructure.parsers.ruby_analyzer import DummyAnalyzer
from strange_uta_game.frontend.editor.fulltext_interface import RubyInterface
from strange_uta_game.frontend.settings.app_settings import AppSettings
from strange_uta_game.frontend.settings.checkpoint_ignore_dialog import (
    CheckpointIgnoreDialog,
)
from strange_uta_game.frontend.settings.sub_interfaces.auto_check import (
    AutoCheckSubInterface,
)


@pytest.fixture
def settings(tmp_path, monkeypatch):
    monkeypatch.setattr(AppSettings, "get_config_dir", staticmethod(lambda: tmp_path))
    return AppSettings()


def _edit(button, *, toggle=(), cancel=False, clear=False):
    initial = set()

    def handle_dialog(dialog):
        assert not dialog.findChildren(QLineEdit)
        initial.update(k for k, box in dialog.checkboxes.items() if box.isChecked())
        if clear:
            dialog.findChild(TransparentPushButton).click()
        for key in toggle:
            dialog.checkboxes[key].click()
        if cancel:
            dialog.reject()
        else:
            dialog.findChild(PrimaryPushButton).click()
        return dialog.result()

    with patch.object(CheckpointIgnoreDialog, "exec", handle_dialog):
        button.click()
    return initial


def test_two_entry_points_save_cancel_and_clear(qtbot, settings):
    key = CheckpointIgnoreDialog.SETTINGS_KEY
    assert settings.get(key) == []
    settings.set("auto_check.delete_checkpoint_types", ["hiragana"])
    page = AutoCheckSubInterface()
    qtbot.addWidget(page)
    page.connect_signals()
    page.load_settings(settings)
    assert _edit(page.btn_ignored_types, toggle=["symbol", "space"]) == set()
    settings.reload()
    assert set(settings.get(key)) == {"symbol", "space"}

    editor = RubyInterface()
    qtbot.addWidget(editor)
    project = Project(sentences=[Sentence.from_text("あい", "s1")])
    editor.set_project(project)
    editor.text_edit.setPlainText("未应用的修改")
    assert _edit(editor.btn_cp_filter, toggle=["space"], cancel=True) == {"symbol", "space"}
    assert _edit(editor.btn_cp_filter, toggle=["space", "alphabet"]) == {"symbol", "space"}
    assert not editor._cp_filter_dot.isHidden()
    assert editor.btn_cp_filter.accessibleName() == editor.btn_cp_filter.toolTip()
    assert editor.text_edit.toPlainText() == "未应用的修改"
    assert editor.is_dirty() and not editor._ruby_analyzing
    assert project.sentences[0].text == "あい"

    # 旧设置页的后续保存不应回滚全文本入口做出的更改。
    page.collect_settings(settings)
    settings.save()
    settings.reload()
    assert _edit(page.btn_ignored_types, clear=True) == {"symbol", "alphabet"}
    assert _edit(editor.btn_cp_filter, cancel=True) == set()
    assert editor._cp_filter_dot.isHidden()
    assert settings.get("auto_check.delete_checkpoint_types") == ["hiragana"]


@pytest.mark.parametrize(("text", "category"), [
    ("あア", "hiragana"), ("春天", "kanji"), ("사랑", "hangul"),
])
def test_update_button_uses_saved_filter(qtbot, settings, monkeypatch, text, category):
    monkeypatch.setattr(settings, "build_ruby_analyzer", lambda *a, **kw: DummyAnalyzer())
    monkeypatch.setattr(settings, "load_effective_dictionary", lambda: [])
    sentence = Sentence.from_text(text, "s1")
    sentence.characters[0].set_ruby(Ruby(parts=[RubyPart(text="はる")]))
    project = Project(sentences=[sentence])
    editor = RubyInterface()
    qtbot.addWidget(editor)
    editor.set_project(project)
    _edit(editor.btn_cp_filter, toggle=[category])
    assert sentence.characters[0].check_count > 0
    editor.btn_update_cp.click()
    qtbot.waitUntil(lambda: not editor._ruby_analyzing, timeout=5000)
    first, second = project.sentences[0].characters
    assert first.check_count == 0
    assert "".join(part.text for part in first.ruby.parts) == "はる"
    assert second.check_count == (1 if text == "あア" else 0)


def test_narrow_toolbar_keeps_filter_and_editor_separate(qtbot, settings):
    editor = RubyInterface()
    qtbot.addWidget(editor)
    editor.resize(760, 640)
    editor.show()
    qtbot.waitExposed(editor)
    group = editor.btn_update_cp.parentWidget()
    assert editor.btn_cp_filter.parentWidget() is group
    assert editor.rect().contains(group.geometry())
    assert group.geometry().bottom() < editor.text_edit.y()
    assert editor.lbl_ch_font.parentWidget().geometry().bottom() < editor.text_edit.y()
