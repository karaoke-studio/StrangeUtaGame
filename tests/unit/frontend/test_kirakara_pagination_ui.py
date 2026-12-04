"""Kirakara 分页开关的工程范围、显隐和后台分组导出。"""

import time
from copy import deepcopy
from types import SimpleNamespace

import pytest
from PyQt6.QtCore import Qt

from strange_uta_game.backend.domain import AxisGroup, Project, Sentence, Singer
from strange_uta_game.backend.infrastructure.parsers.kasugamuki_format import (
    sentences_from_kasugamuki,
)
from strange_uta_game.frontend.export.export_interface import ExportInterface
from strange_uta_game.frontend.settings.app_settings import AppSettings


@pytest.fixture(autouse=True)
def _isolate_export_settings(monkeypatch):
    # 默认接受提醒，让测试只关注工程状态和实际导出结果。
    monkeypatch.setattr(
        "strange_uta_game.frontend.export.export_interface.message_question",
        lambda *args, **kwargs: True,
    )
    settings = AppSettings()
    previous = deepcopy(settings.get("export"))
    settings.set("export.default_format", "TXT")
    yield
    settings.set("export", previous)
    settings.save()


def _select_format(page, name):
    for index in range(page.format_list.count()):
        if page.format_list.item(index).data(Qt.ItemDataRole.UserRole) == name:
            page.format_list.setCurrentRow(index)
            return
    raise AssertionError(name)


def _drain_export(page, qapp):
    deadline = time.monotonic() + 15
    while page._exporting and time.monotonic() < deadline:
        qapp.processEvents()
        thread = getattr(page, "_export_thread", None)
        if thread is not None:
            thread.wait(50)
    qapp.processEvents()
    assert not page._exporting, "导出线程未完成"


def _timed_line(text, singer_id):
    if not text:
        return Sentence(singer_id=singer_id)
    sentence = Sentence.from_text(text, singer_id)
    sentence.characters[0].add_timestamp(1000)
    sentence.characters[-1].set_sentence_end_ts(1500)
    return sentence


def test_pagination_checkbox_is_kirakara_only_and_off_by_default(qapp):
    page = ExportInterface()
    assert not page._chk_auto_pagination.isChecked()
    assert page._chk_auto_pagination.isHidden()
    _select_format(page, "Kirakara")
    assert not page._chk_auto_pagination.isHidden()
    _select_format(page, "Nicokara (带注音)")
    assert page._chk_auto_pagination.isHidden()
    page.deleteLater()
    qapp.processEvents()


@pytest.mark.parametrize("replacement", ["new", "reopen", "close"])
def test_pagination_resets_when_project_context_changes(qapp, replacement):
    page = ExportInterface()
    project = Project()
    project.sentences = [_timed_line("A", project.singers[0].id)]
    page.set_project(project)
    page._chk_auto_pagination.setChecked(True)
    assert len(page._kirakara_pages) == 1
    page._kirakara_page_overrides[page._kirakara_pages[0].key] = "L"
    page.set_project(project)
    assert page._chk_auto_pagination.isChecked()

    following = {
        "new": Project,
        "reopen": lambda: deepcopy(project),
        "close": lambda: None,
    }[replacement]()
    page.set_project(following)
    assert not page._chk_auto_pagination.isChecked()
    assert not page._kirakara_page_overrides
    assert not page.btn_kirakara_pages.isEnabled()
    page.deleteLater()
    qapp.processEvents()


def test_store_project_notifications_use_project_scoped_pagination(qapp, monkeypatch):
    page = ExportInterface()
    project = Project()
    page.set_project(project)
    page._store = SimpleNamespace(project=project)
    monkeypatch.setattr(page, "_sync_default_filename", lambda: None)
    monkeypatch.setattr(page, "_sync_default_output_dir", lambda **kwargs: None)
    monkeypatch.setattr(page, "_refresh_axis_group_summary", lambda: None)
    page._chk_auto_pagination.setChecked(True)

    for change in ("lyrics", "rubies", "timetags", "singers", "project"):
        page._on_data_changed(change)
        assert page._chk_auto_pagination.isChecked()

    page._store.project = Project()
    page._on_data_changed("project")
    assert page._project is page._store.project
    assert not page._chk_auto_pagination.isChecked()
    page.deleteLater()
    qapp.processEvents()


def test_multiple_krl_exports_disable_pagination_until_single_file(qapp, tmp_path):
    project = Project(
        singers=[
            Singer(name="A", color="#FF0000", is_default=True),
            Singer(name="B", color="#00FF00"),
        ]
    )
    a, b = (s.id for s in project.singers)
    project.sentences = [
        _timed_line(text, sid)
        for text, sid in [
            ("A", a),
            ("B", a),
            ("C", b),
            ("", a),
            ("", a),
            ("D", a),
            ("E", b),
        ]
    ]
    project.set_axis_groups(
        [AxisGroup(name="a", singer_ids=[a]), AxisGroup(name="b", singer_ids=[b])]
    )

    page = ExportInterface()
    page.set_project(project)
    page._refresh_axis_group_summary()
    page.line_output.setText(str(tmp_path))
    page.line_filename.setText("pages")
    _select_format(page, "Kirakara")
    page._chk_export_romaji.setChecked(False)
    assert not page._chk_auto_pagination.isEnabled()
    page._chk_auto_pagination.setChecked(True)
    assert not page._chk_auto_pagination.isChecked()

    page._on_export()
    _drain_export(page, qapp)
    a_text = (tmp_path / "pages_a.krl").read_text(encoding="utf-8")
    b_text = (tmp_path / "pages_b.krl").read_text(encoding="utf-8")
    assert "【>" not in a_text
    assert "【>" not in b_text
    assert [s.text for s in sentences_from_kasugamuki(a_text, a) if s.text] == [
        "A",
        "B",
        "D",
    ]
    assert [s.text for s in sentences_from_kasugamuki(b_text, b) if s.text] == [
        "C",
        "E",
    ]

    project.set_axis_groups([AxisGroup(name="a", singer_ids=[a])])
    page._refresh_axis_group_summary()
    assert page._chk_auto_pagination.isEnabled()
    assert not page._chk_auto_pagination.isChecked()
    page._chk_auto_pagination.setChecked(True)
    page.line_filename.setText("single")
    page._on_export()
    _drain_export(page, qapp)
    single_text = (tmp_path / "single.krl").read_text(encoding="utf-8")
    assert [line for line in single_text.splitlines() if line.startswith("【>")] == [
        "【>LR】",
        "【>C】",
    ]
    project.set_axis_groups(
        [AxisGroup(name="a", singer_ids=[a]), AxisGroup(name="b", singer_ids=[b])]
    )
    page._refresh_axis_group_summary()
    assert not page._chk_auto_pagination.isEnabled()
    assert not page._chk_auto_pagination.isChecked()
    page.deleteLater()
    qapp.processEvents()
