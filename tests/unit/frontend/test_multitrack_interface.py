"""真实 Qt 控件中的多轴预览、切换、撤销和导出交接。"""

from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from PyQt6.QtCore import Qt
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QTabBar

from strange_uta_game.backend.application import CommandManager, TimingService
from strange_uta_game.backend.application.export_service import ExportService
from strange_uta_game.backend.application.lyric_tracks import row_times
from strange_uta_game.backend.domain import (
    LyricTrack,
    Project,
    Ruby,
    RubyPart,
    Sentence,
    Singer,
)
from strange_uta_game.backend.infrastructure.persistence.sug_io import SugProjectParser
from strange_uta_game.frontend.editor.fulltext_interface import RubyInterface
from strange_uta_game.frontend.editor.timing.singer_decoration_dialog import (
    SingerDecorationDialog,
)
from strange_uta_game.frontend.editor.timing.sug_concat_dialog import SugEntry
from strange_uta_game.frontend.editor.timing.sug_concat_worker import SugConcatWorker
from strange_uta_game.frontend.editor.timing.track_dialogs import (
    CopyLineTimesDialog,
    ImportTracksDialog,
)
from strange_uta_game.frontend.editor.timing_interface import EditorInterface
from strange_uta_game.frontend.export.export_interface import (
    ExportInterface,
    prepare_export_jobs,
)
from strange_uta_game.frontend.main_window import MainWindow
from strange_uta_game.frontend.project_store import ProjectStore
from strange_uta_game.frontend.settings.app_settings import AppSettings
from strange_uta_game.frontend.workers import ExportTaskWorker


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def project():
    p = Project()
    p.singers[0].name = "主歌"
    p.singers[0].is_placeholder = False
    p.singers.extend(Singer(name=name, color="#ff7777") for name in ("和声1", "和声2"))
    p.tracks.append(LyricTrack(name="翻译"))
    for i, track in enumerate(p.tracks):
        for j, sid in enumerate(s.id for s in p.singers):
            row = Sentence.from_text(("春夏秋", "風雨雪")[i][j] * 3, sid)
            row.characters[0].add_timestamp(i * 10000 + j * 1000 + 100)
            row.characters[-1].set_sentence_end_ts(i * 10000 + j * 1000 + 850)
            track.sentences.append(row)
    return p


@pytest.fixture
def editor(qapp, project):
    engine = MagicMock()
    engine.is_playing.return_value = False
    engine.get_display_position_ms.return_value = 0
    engine.get_position_ms.return_value = 0
    engine.get_duration_ms.return_value = 0
    history = CommandManager()
    service = TimingService(engine, history)
    service.set_project(project)
    widget = EditorInterface()
    store = ProjectStore()
    history.set_on_state_changed(store.mark_dirty)
    widget.set_timing_service(service)
    widget.set_store(store)
    store.load_project(project)
    widget.resize(1240, 820)
    widget.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    widget.show()
    qapp.processEvents()
    widget.preview.grab()
    engine.reset_mock()
    yield widget
    widget.close()
    widget.deleteLater()
    qapp.processEvents()


def click_eye(tabs, index, solo=False):
    eye = tabs.tabButton(index, QTabBar.ButtonPosition.LeftSide)
    QTest.mouseClick(
        eye,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.AltModifier if solo else Qt.KeyboardModifier.NoModifier,
    )
    QApplication.processEvents()


def test_overlay_is_a_compact_child_and_eyes_do_not_reset_selection(editor, project):
    bar = editor.track_bar
    view = editor.preview
    a, b = project.tracks
    assert bar.parentWidget() is view
    assert bar.isVisible() and bar.tabs.height() > 20
    assert bar.width() < view.width() // 2 and bar.height() < 40
    assert bar.tabs.tabText(0) == "主轴"
    bounds = view.geometry()
    view._set_legacy_selection_range(0, 1, 1, 2)
    selection = view.get_normalized_selection()
    click_eye(bar.tabs, 1)
    assert view.geometry() == bounds
    assert not b.visible and project.active_track is a
    assert view.get_normalized_selection() == selection == (0, 1, 1, 2)
    click_eye(bar.tabs, 0)
    assert a.visible
    click_eye(bar.tabs, 1, solo=True)
    assert b.visible and not a.visible and project.active_track is b
    click_eye(bar.tabs, 1, solo=True)
    assert a.visible and not b.visible and project.active_track is a
    QTest.mouseClick(
        bar.tabs, Qt.MouseButton.LeftButton, pos=bar.tabs.tabRect(1).center()
    )
    assert b.visible and project.active_track is b
    click_eye(bar.tabs, 1)
    assert project.active_track is a
    assert not editor._timing_service.can_undo()
    audio = editor._timing_service._audio_engine
    audio.load.assert_not_called()
    audio.stop.assert_not_called()
    audio.seek.assert_not_called()


def test_reference_click_uses_row_and_character_even_when_times_are_unrelated(
    editor, project
):
    a, b = project.tracks
    view = editor.preview
    hit = next(
        rect
        for rect, tid, row, char in view._reference_hits
        if tid == b.id and row == 0 and char == 1
    )
    QTest.mouseClick(view, Qt.MouseButton.LeftButton, pos=hit.center())
    assert project.active_track is b
    assert (view._focus_line_idx, view._focus_char_idx) == (0, 1)
    assert editor._timing_service._project is project
    assert view._reference_tracks == [a]
    editor._store.before_serialize.emit()
    assert b.cursor[:2] == (0, 1)


def test_singer_labels_follow_settings_assignments_and_active_track(editor, project, tmp_path):
    from strange_uta_game.frontend.settings.app_settings import AppSettings

    settings = AppSettings(config_path=tmp_path / "config.json")
    editor.settingInterface = SimpleNamespace(get_settings=lambda: settings)
    view = editor.preview
    settings.set("ui.show_singer_labels", False)
    settings.set("ui.singer_label_width", 96)
    editor._store.notify("settings")
    view.grab()
    assert not view._singer_label_hits

    settings.set("ui.show_singer_labels", True)
    editor._store.notify("settings")
    view.grab()
    rect, singers = view._singer_label_hits[0]
    assert rect.width() == 96 and singers == (project.singers[0],)
    project.sentences[0].characters[1].singer_id = project.singers[1].id
    editor._store.notify("singers")
    view.grab()
    assert view._singer_label_hits[0][1] == tuple(project.singers[:2])

    tabs = editor.track_bar.tabs
    QTest.mouseClick(tabs, Qt.MouseButton.LeftButton, pos=tabs.tabRect(1).center())
    view.grab()
    assert project.active_track is project.tracks[1]
    assert view._singer_label_hits[0][1] == (project.singers[0],)


def test_singer_labels_button_is_per_track_and_leaves_default_untouched(
    editor, project, tmp_path
):
    from PyQt6.QtGui import QColor
    from qfluentwidgets import themeColor

    settings = AppSettings(config_path=tmp_path / "config.json")
    editor.settingInterface = SimpleNamespace(get_settings=lambda: settings)
    settings.set("ui.alignment_margin", 0)
    settings.set("ui.singer_label_width", 112)
    editor._store.notify("settings")
    bar, view = editor.track_bar, editor.preview
    button = bar.singer_labels_button
    a, b = project.tracks
    assert settings.get("ui.show_singer_labels") is True
    assert button.isVisible() and button.isChecked()
    assert button.text() == "演唱者显示"
    assert button.parentWidget() is view
    assert button.geometry().right() < bar.x()
    assert button.y() == bar.y() and button.height() == bar.height()
    assert a.show_singer_labels is None and b.show_singer_labels is None

    button.setAttribute(Qt.WidgetAttribute.WA_UnderMouse, False)
    accent = QColor(themeColor())
    sample = (6, button.height() // 2)
    actual = button.grab().toImage().pixelColor(*sample)
    assert actual.getRgb() == accent.getRgb()
    view.grab()
    assert view._singer_label_hits
    shown_x = view._char_hitboxes[0][0].x()
    assert shown_x == view._text_origin + 112

    QTest.mouseClick(button, Qt.MouseButton.LeftButton)
    assert not button.isChecked()
    assert a.show_singer_labels is False and b.show_singer_labels is None
    assert settings.get("ui.show_singer_labels") is True
    button.setAttribute(Qt.WidgetAttribute.WA_UnderMouse, False)
    assert (
        button.grab().toImage().pixelColor(*sample).getRgb()
        == accent.darker(155).getRgb()
    )
    view.grab()
    assert not view._singer_label_hits
    assert view._char_hitboxes[0][0].x() == view._text_origin

    QTest.mouseClick(
        bar.tabs, Qt.MouseButton.LeftButton, pos=bar.tabs.tabRect(1).center()
    )
    view.grab()
    assert project.active_track is b and button.isChecked()
    assert view._singer_label_hits and view._char_hitboxes[0][0].x() == shown_x

    QTest.mouseClick(button, Qt.MouseButton.LeftButton)
    view.grab()
    assert b.show_singer_labels is False and not button.isChecked()
    assert not view._singer_label_hits

    QTest.mouseClick(
        bar.tabs, Qt.MouseButton.LeftButton, pos=bar.tabs.tabRect(0).center()
    )
    view.grab()
    assert project.active_track is a and not button.isChecked()
    assert not view._singer_label_hits
    QTest.mouseClick(button, Qt.MouseButton.LeftButton)
    view.grab()
    assert a.show_singer_labels is True and button.isChecked()
    assert view._singer_label_hits

    # 软件默认只影响跟随它的轴；单独选择过的 A 不会被改写。
    settings.set("ui.show_singer_labels", False)
    editor._store.notify("settings")
    view.grab()
    assert not settings.get("ui.show_singer_labels")
    assert button.isChecked() and view._singer_label_hits
    QTest.mouseClick(
        bar.tabs, Qt.MouseButton.LeftButton, pos=bar.tabs.tabRect(1).center()
    )
    view.grab()
    assert not button.isChecked() and not view._singer_label_hits

    new_track = LyricTrack(name="新轴", sentences=deepcopy(a.sentences))
    project.tracks.append(new_track)
    project.select_track(new_track.id)
    editor._refresh_track_view()
    view.grab()
    assert new_track.show_singer_labels is None
    assert not button.isChecked() and not view._singer_label_hits
    QTest.mouseClick(button, Qt.MouseButton.LeftButton)
    view.grab()
    assert new_track.show_singer_labels is True and button.isChecked()
    assert view._singer_label_hits
    assert settings.get("ui.show_singer_labels") is False


def test_singer_toggle_preserves_pending_lyrics(editor, project):
    bar, entry = editor.track_bar, editor.track_input
    bar.create("times")
    QTest.keyClick(bar.edit, Qt.Key.Key_Escape)
    assert entry.begin()
    entry.setText("未完成")
    entry.setCursorPosition(1)
    QTest.mouseClick(bar.singer_labels_button, Qt.MouseButton.LeftButton)
    assert entry.text() == "未完成" and entry.cursorPosition() == 1
    assert not project.active_track.sentences[0].characters
    assert project.active_track.show_singer_labels is False


def test_singer_toggle_wraps_clear_of_track_controls(editor):
    bar, view = editor.track_bar, editor.preview
    button = bar.singer_labels_button
    view.setFixedWidth(240)
    QApplication.processEvents()
    assert button.geometry().bottom() < bar.y()
    assert view.rect().contains(bar.geometry())
    assert view._overlay_bottom > bar.geometry().bottom()
    view.setFixedWidth(800)
    QApplication.processEvents()
    assert button.y() == bar.y() and button.geometry().right() < bar.x()


def test_singer_labels_button_follows_language_switch(editor, qapp):
    from importlib.resources import files

    from PyQt6.QtCore import QEvent, QTranslator

    button = editor.track_bar.singer_labels_button
    assert button.text() == "演唱者显示"
    for code, text, tip in (
        ("en_US", "Singer labels", "Toggle singer labels for the current lyric track"),
        ("ja_JP", "歌手表示", "現在の歌詞トラックの歌手ラベル表示を切り替えます"),
    ):
        catalog = files("strange_uta_game.frontend.localization") / "translations" / f"app.{code}.qm"
        translator = QTranslator()
        assert translator.load(str(catalog))
        qapp.installTranslator(translator)
        try:
            QApplication.sendEvent(button, QEvent(QEvent.Type.LanguageChange))
            assert button.text() == text and button.toolTip() == tip
        finally:
            qapp.removeTranslator(translator)
    QApplication.sendEvent(button, QEvent(QEvent.Type.LanguageChange))
    assert button.text() == "演唱者显示"


@pytest.mark.parametrize(
    ("key", "modifiers"),
    [
        (Qt.Key.Key_Return, Qt.KeyboardModifier.NoModifier),
        (Qt.Key.Key_Enter, Qt.KeyboardModifier.KeypadModifier),
    ],
)
def test_rename_enter_does_not_split_lyrics(editor, project, key, modifiers):
    bar = editor.track_bar
    track = project.active_track
    old_name = track.name
    before = deepcopy(track.sentences)
    # 未绑定快捷键的 Enter 由编辑器直接执行断行。
    editor._settings_loaded = True
    editor._key_map_short = {}
    editor._key_map_long = {}
    editor.preview.set_focus_position(0, 0)
    bar.rename(bar.tabs.currentIndex())
    bar.edit.setText("副歌")
    QTest.keyClick(bar.edit, key, modifiers)

    assert bar.edit.isHidden()
    assert track.name == "副歌"
    assert track.sentences == before
    editor._on_undo()
    assert track.name == old_name


def test_reorder_rename_duplicate_delete_and_undo(editor, project, monkeypatch):
    bar = editor.track_bar
    a, b = project.tracks
    bar.tabs.moveTab(1, 0)
    assert project.tracks == [b, a]
    assert project.primary_track_id == a.id
    bar.create("copy")
    assert bar.edit.isVisible() and bar.edit.height() <= bar.tabs.height()
    bar.edit.setText("副歌")
    QTest.keyClick(bar.edit, Qt.Key.Key_Return)
    new = project.active_track
    assert new.name == "副歌" and new.id != a.id
    assert new.sentences[0].id != a.sentences[0].id
    assert len(new.sentences) == 3
    assert bar.delete_button.isVisible() and "副歌" in bar.delete_button.toolTip()
    confirm = MagicMock(side_effect=[False, True])
    monkeypatch.setattr(
        "strange_uta_game.frontend.editor.timing.track_bar.message_question", confirm
    )
    QTest.mouseClick(bar.delete_button, Qt.MouseButton.LeftButton)
    assert project.active_track is new and len(project.tracks) == 3
    assert (
        "副歌" in confirm.call_args.args[2]
        and confirm.call_args.kwargs["default_cancel"]
    )
    QTest.mouseClick(bar.delete_button, Qt.MouseButton.LeftButton)
    assert project.tracks == [b, a]
    assert project.active_track is a
    editor._on_undo()
    assert project.active_track is new
    editor._on_undo()
    assert new.name != "副歌"
    editor._on_undo()
    editor._on_undo()
    assert project.tracks == [a, b]
    assert bar.tabs.tabData(0) == a.id


def test_timed_blank_paste_and_enter_only_change_current_track(editor, project):
    bar = editor.track_bar
    a, b = project.tracks
    before = deepcopy(a.sentences)
    bar.create("times")
    QTest.keyClick(bar.edit, Qt.Key.Key_Escape)
    template = project.active_track
    editor._paste_chars_at_cursor("星空\n月光\n余晖\n尾声")
    assert [s.text for s in template.sentences] == ["星空", "月光", "余晖", "尾声"]
    assert [row_times(row) for row in template.sentences] == [
        (100, 850),
        (1100, 1850),
        (2100, 2850),
        (None, None),
    ]
    editor.preview.set_focus_position(0, 0)
    editor._insert_line_break_at_current()
    assert [s.text for s in template.sentences[:2]] == ["星", "空"]
    assert a.sentences == before and len(b.sentences) == 3
    bar.select(b.id)
    editor._on_undo()
    assert project.active_track is template and template.sentences[0].text == "星空"
    editor._on_undo()
    assert not template.sentences[0].characters
    assert row_times(template.sentences[0]) == (100, 850)
    editor._on_redo()
    assert template.sentences[0].text == "星空"


def test_batch_groups_export_and_snapshot_include_hidden_tracks(
    qapp, project, tmp_path
):
    page = ExportInterface()
    page.set_project(project)
    panel = page.track_panel
    a, b = project.tracks
    b.visible = False
    assert panel.ids == [a.id, b.id]
    panel.select("visible")
    assert panel.ids == [a.id]
    panel.select("all")
    panel.split()
    assert len(a.axis_groups) == len(b.axis_groups) == 3
    assert a.axis_groups[0].id != b.axis_groups[0].id
    panel.set_primary(b.id)
    assert not b.visible and project.active_track is a
    jobs = prepare_export_jobs(
        page, project, "TXT", tmp_path / "song.txt", track_ids=panel.ids
    )
    assert len(jobs) == 6
    files = run_exports(project, jobs)
    for track, texts in ((a, "春夏秋"), (b, "風雨雪")):
        for group, text in zip(track.axis_groups, texts):
            path = tmp_path / f"song_{track.name}_{group.name}.txt"
            assert path in files
            exported = path.read_text(encoding="utf-8-sig")
            assert text * 3 in exported
            assert all(c * 3 not in exported for c in "春夏秋風雨雪" if c != text)
    panel.select("active")
    store = ProjectStore()
    store.load_project(project)
    payload = MainWindow.export_to_next_payload(SimpleNamespace(_store=store))
    outputs = payload["track_plan"]["outputs"]
    assert len(outputs) == 6 and outputs[0]["track_id"] == b.id
    assert len({(o["track_id"], o["group_id"]) for o in outputs}) == 6
    assert sum(out["is_primary"] for out in outputs) == 1
    payload["project"].tracks[1].sentences.clear()
    payload["track_plan"]["outputs"][0]["singer_ids"].clear()
    assert len(b.sentences) == 3 and b.axis_groups[0].singer_ids
    page.close()
    page.deleteLater()


def run_exports(project, jobs):
    worker = ExportTaskWorker(project, ExportService(), jobs)
    errors, done = [], {}
    worker.error.connect(errors.append)
    worker.finished.connect(done.update)
    worker.run()
    assert not errors
    assert done["failed"] == [] and not done["cancelled"]
    return [Path(path) for path in done["exported"]]


@pytest.mark.parametrize(
    ("name", "extension", "mode", "expected"),
    [
        (
            "SRT",
            "srt",
            "multiline",
            ["00:00:00,100 --> 00:00:00,850", "春春春\n風風風"],
        ),
        ("LRC (逐行)", "lrc", "joined", ["春春春 / 風風風", "夏夏夏 / 雨雨雨"]),
        ("LRC (逐行)", "lrc", "same_time", ["[00:00.100]春春春", "[00:00.100]風風風"]),
        (
            "ASS",
            "ass",
            "layers",
            ["Style: 1_主轴,", "Style: 2_翻译,", "Dialogue: 1,", ",2_翻译,"],
        ),
        (
            "TXT",
            "txt",
            "interleave",
            ["春春春", "風風風", "夏夏夏", "雨雨雨", "秋秋秋", "雪雪雪"],
        ),
        (
            "TXT",
            "txt",
            "time",
            ["春春春", "夏夏夏", "秋秋秋", "風風風", "雨雨雨", "雪雪雪"],
        ),
    ],
)
def test_combined_export_writes_expected_file(
    qapp, project, tmp_path, name, extension, mode, expected
):
    ids = [t.id for t in project.tracks]
    path = tmp_path / f"combined.{extension}"
    jobs = prepare_export_jobs(
        None,
        project,
        name,
        path,
        track_ids=ids,
        combine={"track_ids": ids, "mode": mode},
    )
    assert run_exports(project, jobs) == [path]
    text = path.read_text(encoding="utf-8-sig")
    for item in expected:
        assert item in text
    assert [text.index(item) for item in expected] == sorted(
        text.index(item) for item in expected
    )


def test_sug_concat_keeps_row_alignment_and_offsets(qapp, project, tmp_path):
    a, b = project.tracks
    b.sentences.pop()
    path1 = tmp_path / "song1.sug"
    path2 = tmp_path / "song2.sug"
    SugProjectParser.save(project, str(path1))
    SugProjectParser.save(project.for_track(a.id), str(path2))
    entries = [
        SugEntry(file_path=str(path), duration_ms=15000, gap_ms=100)
        for path in [path2, path1, path2]
    ]
    worker = SugConcatWorker(entries, "串烧", 0)
    results, errors = [], []
    worker.finished.connect(lambda out, n: results.append(out))
    worker.error.connect(errors.append)
    worker.run()
    assert not errors
    main, translation = results[0].tracks
    assert len(main.sentences) == len(translation.sentences) == 9
    assert [row.text for row in translation.sentences] == [
        "",
        "",
        "",
        "風風風",
        "雨雨雨",
        "",
        "",
        "",
        "",
    ]
    assert row_times(translation.sentences[3]) == (25200, 25950)
    assert row_times(main.sentences[6]) == (30300, 31050)


def test_dialogs_copy_only_selected_rows_and_choose_incoming_tracks(editor, project):
    a, b = project.tracks
    picker = ImportTracksDialog(project, "song.sug", editor)
    assert picker.selected() == [a.id, b.id]
    picker.checks[a.id].setChecked(False)
    assert picker.selected() == [b.id]
    picker.checks[b.id].setChecked(False)
    assert not picker.confirm.isEnabled()
    copy = CopyLineTimesDialog(project, (1, 1), editor, from_current=True)
    assert not copy.confirm.isEnabled()
    copy.mode.setCurrentIndex(1)
    copy.only_selection.setChecked(True)
    assert copy.confirm.isEnabled() and copy.candidate.changed == 1
    assert [row_times(row) for row in copy.candidate.sentences] == [
        (10100, 10850),
        (1100, 1850),
        (12100, 12850),
    ]
    copy.target.setCurrentIndex(0)
    assert not copy.confirm.isEnabled()
    assert row_times(b.sentences[1]) == (11100, 11850)


def test_track_dialog_default_survives_invalid_then_valid_selection(qtbot, project):
    picker = ImportTracksDialog(project, "song.sug", None)
    qtbot.addWidget(picker)
    picker.show()
    qtbot.waitExposed(picker)
    first, second = picker.checks.values()
    first.click()
    second.click()
    assert not picker.confirm.isEnabled()
    second.click()
    assert picker.confirm.isEnabled() and picker.confirm.isDefault()
    with qtbot.waitSignal(picker.accepted):
        QTest.keyClick(picker, Qt.Key.Key_Return)
    assert picker.selected() == [project.tracks[1].id]

    copy = CopyLineTimesDialog(project, None, None)
    qtbot.addWidget(copy)
    copy.show()
    qtbot.waitExposed(copy)
    assert not copy.confirm.isEnabled()
    copy.mode.setCurrentIndex(1)
    assert copy.confirm.isEnabled() and copy.confirm.isDefault()
    with qtbot.waitSignal(copy.accepted):
        QTest.keyClick(copy, Qt.Key.Key_Return)


@pytest.fixture
def decoration_settings(tmp_path, monkeypatch):
    settings = AppSettings(config_path=str(tmp_path / "config.json"))
    monkeypatch.setattr(
        "strange_uta_game.frontend.editor.timing.singer_decoration_dialog.AppSettings",
        lambda: settings,
    )
    return settings


def test_singer_decoration_dialog_defaults_and_independent_switches(
    project, qtbot, decoration_settings
):
    project.singers.append(Singer(name="未使用"))
    dialog = SingerDecorationDialog(project)
    qtbot.addWidget(dialog)
    assert dialog.singer.count() == len(project.singers)
    assert dialog.singer.currentData() == project.singers[0].id
    assert dialog.use_prefix.isChecked() and dialog.use_suffix.isChecked()
    assert (dialog.prefix.text(), dialog.suffix.text()) == ("（", "）")
    assert dialog.advance.text() == dialog.delay.text() == ""
    assert dialog.advance.placeholderText() == dialog.delay.placeholderText() == "留空仅插文字"
    assert dialog.options.advance_ms is dialog.options.delay_ms is None
    assert dialog.preview.text() == "（春春春）"

    dialog.singer.setCurrentIndex(1)
    dialog.prefix.clear()
    assert dialog.prefix.placeholderText() and "前装饰" in dialog.hint.text()
    assert not dialog.execute_button.isEnabled()
    dialog.prefix.setText("【( ")
    dialog.delay.setText("0")
    assert dialog.preview.text() == "【( 夏夏夏）"
    assert dialog.options.delay_ms == 0
    dialog.advance.setText("-1")
    assert not dialog.execute_button.isEnabled()
    dialog.use_prefix.setChecked(False)
    assert not dialog.prefix.isEnabled() and not dialog.advance.isEnabled()
    assert dialog.options.prefix == "" and dialog.options.advance_ms is None
    assert dialog.execute_button.isEnabled()
    dialog.use_suffix.setChecked(False)
    assert not dialog.execute_button.isEnabled()
    dialog.use_suffix.setChecked(True)
    dialog.suffix.clear()
    assert dialog.suffix.placeholderText() and "后装饰" in dialog.hint.text()
    assert not dialog.execute_button.isEnabled()
    dialog.suffix.setText("  ")
    assert not dialog.execute_button.isEnabled()
    dialog.suffix.setText(" 】")
    assert dialog.preview.text() == "夏夏夏 】"
    dialog.singer.setCurrentIndex(3)
    assert dialog.options is None and not dialog.execute_button.isEnabled()
    assert [r.text for r in project.sentences] == ["春春春", "夏夏夏", "秋秋秋"]


def test_decorate_from_edit_menu_is_one_undo_across_tracks(
    editor, project, decoration_settings, tmp_path
):
    active, other = project.tracks
    active.sentences[0].characters[1].singer_id = project.singers[1].id
    editor.track_bar.select(active.id, 1, 1)
    assert editor._resolve_target_char() == (1, 1)
    before = deepcopy(active.sentences)
    other_before = deepcopy(other.sentences)
    service = editor._timing_service
    history = service.command_manager
    action = next(
        a for a in editor.toolbar.btn_edit.menu().actions()
        if a.text() == "插入演唱者装饰文本"
    )
    action.trigger()
    dialog = editor._singer_decoration_dialog
    assert dialog.singer.currentData() == project.singers[1].id
    assert "2" in dialog.summary.text()
    dialog.prefix.setText("【（")
    dialog.advance.setText("40")
    dialog.delay.setText("120")
    dialog.cancel_button.click()
    assert editor._singer_decoration_dialog is None
    assert active.sentences == before and not history.can_undo()
    assert not editor._store.dirty
    action.trigger()
    dialog = editor._singer_decoration_dialog
    assert dialog.isVisible() and not dialog.isModal()
    assert (dialog.prefix.text(), dialog.advance.text(), dialog.delay.text()) == (
        "【（", "40", "120",
    )
    dialog.execute_button.click()
    assert dialog.isVisible()
    assert dialog.preview.text() == "【（春）"
    assert "2" in dialog.hint.text()
    assert editor._store.dirty
    assert history.get_undo_stack_size() == 1
    assert history.get_undo_description() == "插入演唱者装饰文本"
    assert [r.text for r in active.sentences] == ["春【（春）春", "【（夏夏夏）", "秋秋秋"]
    assert (editor.preview._focus_line_idx, editor.preview._focus_char_idx) == (1, 3)
    row = active.sentences[1]
    assert row.characters[0].timestamps == [1060]
    assert row.characters[0].global_timestamps == [1060 + project.global_offset_ms]
    assert row.characters[-1].all_timestamps == [1850, 1970]
    assert row.characters[-1].global_sentence_end_ts == 1970 + project.global_offset_ms
    assert (1, 5, 1) in service._global_checkpoint_keys
    assert other.sentences == other_before
    after = deepcopy(active.sentences)
    path = str(tmp_path / "decorated.sug")
    SugProjectParser.save(project, path)
    restored = SugProjectParser.load(path).sentences[1]
    assert restored.text == row.text
    assert restored.characters[-1].all_timestamps == [1850, 1970]
    assert restored.characters[1].check_count == 0

    editor.track_bar.select(other.id)
    assert dialog.preview.text() == "【（雨雨雨）"
    editor._on_undo()
    assert project.active_track is active and active.sentences == before
    assert dialog.preview.text() == "【（春）"
    assert (1, 5, 1) not in service._global_checkpoint_keys
    assert not history.can_undo() and history.can_redo()
    editor._on_redo()
    assert active.sentences == after and other.sentences == other_before
    assert (1, 5, 1) in service._global_checkpoint_keys
    assert (editor.preview._focus_line_idx, editor.preview._focus_char_idx) == (1, 3)
    dialog.cancel_button.click()
    assert active.sentences == after and history.get_undo_stack_size() == 1


def test_singer_decoration_repeated_execution_tracks_undo_and_redo(
    editor, project, decoration_settings
):
    history = editor._timing_service.command_manager
    editor._on_insert_singer_decoration()
    dialog = editor._singer_decoration_dialog
    dialog.singer.setCurrentIndex(1)
    dialog.advance.setFocus()
    QTest.keyClick(dialog.advance, Qt.Key.Key_Return)
    assert dialog.isVisible() and dialog.preview.text() == "（夏夏夏）"
    assert decoration_settings.get("singer_decoration.singer_id") == project.singers[1].id
    editor._on_insert_singer_decoration()
    assert editor._singer_decoration_dialog is dialog
    dialog.singer.setCurrentIndex(2)
    dialog.use_suffix.setChecked(False)
    dialog.execute_button.click()
    assert dialog.isVisible() and dialog.preview.text() == "（秋秋秋"
    assert [s.text for s in project.sentences] == ["春春春", "（夏夏夏）", "（秋秋秋"]
    assert history.get_undo_stack_size() == 2
    editor._on_undo()
    assert [s.text for s in project.sentences] == ["春春春", "（夏夏夏）", "秋秋秋"]
    assert dialog.preview.text() == "（秋秋秋"
    editor._on_redo()
    assert dialog.preview.text() == "（（秋秋秋"
    dialog.execute_button.click()
    assert project.sentences[2].text == "（（秋秋秋"
    assert dialog.preview.text() == project.sentences[2].text
    assert history.get_undo_stack_size() == 3
    dialog.delay.setText("007")
    QTest.keyClick(dialog, Qt.Key.Key_Escape)
    assert editor._singer_decoration_dialog is None
    assert decoration_settings.get("singer_decoration.delay_ms") == "007"
    assert history.get_undo_stack_size() == 3


def test_singer_decoration_remembers_fields_switches_and_window(
    project, qtbot, tmp_path, monkeypatch, decoration_settings
):
    dialog = SingerDecorationDialog(project)
    qtbot.addWidget(dialog)
    dialog.show()
    dialog.resize(640, 340)
    dialog.move(40, 55)
    dialog.singer.setCurrentIndex(2)
    dialog.prefix.setText("【  ")
    dialog.advance.setText("0")
    dialog.use_prefix.setChecked(False)
    dialog.suffix.clear()
    dialog.delay.clear()
    dialog.close()
    # 用写入的文件构造独立设置实例，验证重新启动后也能恢复。
    path = tmp_path / "reloaded.json"
    path.write_bytes((tmp_path / "config.json").read_bytes())
    reloaded = AppSettings(config_path=str(path))
    monkeypatch.setattr(
        "strange_uta_game.frontend.editor.timing.singer_decoration_dialog.AppSettings",
        lambda: reloaded,
    )
    project.singers[2].name = "重命名"
    restored = SingerDecorationDialog(project, singer_id=project.singers[1].id)
    qtbot.addWidget(restored)
    restored.show()
    assert restored.singer.currentData() == project.singers[2].id
    assert restored.size() == dialog.size()
    assert restored.pos() == dialog.pos()
    assert not restored.use_prefix.isChecked() and restored.use_suffix.isChecked()
    assert not restored.prefix.isEnabled() and not restored.advance.isEnabled()
    assert (restored.prefix.text(), restored.advance.text()) == ("【  ", "0")
    assert restored.suffix.text() == restored.delay.text() == ""
    assert "后装饰" in restored.hint.text() and not restored.execute_button.isEnabled()
    restored.suffix.setText("】")
    assert restored.options.prefix == "" and restored.options.advance_ms is None
    restored.use_prefix.setChecked(True)
    assert restored.options.advance_ms == 0 and restored.options.delay_ms is None


def test_singer_decoration_recovers_selection_and_refreshes_singers(
    editor, project, decoration_settings, qtbot
):
    editor._on_insert_singer_decoration()
    dialog = editor._singer_decoration_dialog
    dialog.singer.setCurrentIndex(1)
    selected = project.singers.pop(1)
    selected.name = "新和声"
    project.singers.append(selected)
    editor._store.notify("singers")
    assert dialog.singer.currentData() == selected.id
    assert dialog.singer.currentText() == "新和声"
    new_project = Project()
    new_project.singers.append(Singer(name="新和声"))
    editor._store.load_project(new_project)
    assert editor._singer_decoration_dialog is None
    fresh = SingerDecorationDialog(new_project)
    qtbot.addWidget(fresh)
    assert fresh.singer.currentData() == new_project.singers[1].id
    new_project.singers.append(Singer(name="新和声"))
    ambiguous = SingerDecorationDialog(new_project, singer_id=new_project.singers[0].id)
    qtbot.addWidget(ambiguous)
    assert ambiguous.singer.currentData() == new_project.singers[0].id


def test_many_tracks_fit_overlay_and_scroll_both_edges_of_a_single_row(
    editor, project, qapp
):
    view, bar = editor.preview, editor.track_bar
    project.tracks.extend(
        LyricTrack(name=f"翻译 {i}", sentences=deepcopy(project.sentences[:1]))
        for i in range(12)
    )
    for track in project.tracks:
        track.sentences = track.sentences[:1]
    view.setFixedSize(540, 206)
    bar.refresh()
    view.refresh_reference_tracks()
    qapp.processEvents()
    view.grab()
    assert bar.width() < view.width() * 0.6
    assert view._scrollbar.maximum() > 0
    assert view.autoscroll_can_scroll()
    assert any(
        box.top() >= bar.geometry().bottom() and box.bottom() < view.height()
        for box, row, col in view._char_hitboxes
        if row == 0 and col == 0
    )
    bar.tabs.setCurrentIndex(len(project.tracks) - 1)
    qapp.processEvents()
    view.grab()
    assert project.active_track is project.tracks[-1]
    assert view._scrollbar.minimum() < 0
    assert any(
        box.top() >= bar.geometry().bottom() and box.bottom() < view.height()
        for box, row, col in view._char_hitboxes
        if row == 0 and col == 0
    )
    view.autoscroll_scroll_by(-9999)
    view.grab()
    assert any(
        tid == project.tracks[0].id and box.top() >= bar.geometry().bottom()
        for box, tid, row, col in view._reference_hits
    )


def test_new_axis_import_from_text_and_replacement_preserve_project_and_history(
    editor, project
):
    loader = editor._file_loader
    a, b = project.tracks
    project.metadata.title = "歌名"
    before = deepcopy(a.sentences)
    assert loader.load_lyrics_from_text("青空\n\n初雪", new_track_name="新歌词")
    for _ in range(500):
        if loader._lyric_thread is None:
            break
        QTest.qWait(10)
    assert loader._lyric_thread is None
    imported = project.active_track
    assert len(project.tracks) == 3 and imported.name == "新歌词"
    assert [r.text for r in imported.sentences] == ["青空", "", "初雪"]
    assert project.metadata.title == "歌名" and a.sentences == before
    editor._on_undo()
    assert project.tracks == [a, b] and project.active_track is a
    editor._on_redo()
    assert project.active_track is imported
    editor._timing_service._audio_engine.stop.assert_not_called()


def test_late_import_result_cannot_overwrite_another_track(editor, project):
    loader = editor._file_loader
    a, b = project.tracks
    loader._lyric_target_project = project
    loader._lyric_target_track = a.id
    before = deepcopy(b.sentences)
    editor.track_bar.select(b.id)
    loader._on_lyrics_parsed(
        {
            "sentences": [Sentence.from_text("迟到", project.singers[0].id)],
            "new_singers": [],
            "is_nicokara": False,
            "parse_meta": {},
        }
    )
    assert b.sentences == before and a.sentences[0].text == "春春春"


@pytest.mark.parametrize("case", ["default", "cursor", "hidden", "visible"])
def test_load_binds_once_and_defers_waveform_tags(editor, project, monkeypatch, case):
    service = editor._timing_service
    if case in ("default", "cursor"):
        project.tracks.pop()
    elif case == "hidden":
        project.tracks[-1].visible = False
    if case != "default":
        project.active_track.cursor = (2, 1, 0)
    project.global_offset_ms = None
    editor.timeline.set_waveform_visible(True)
    editor._update_time_tags_display()
    assert editor.timeline.waveform_display._handle_index
    rebuild = MagicMock(wraps=service._rebuild_global_checkpoints)
    bind = MagicMock(wraps=editor.preview.set_project)
    collect = MagicMock(wraps=project.collect_all_global_timestamp_ms_with_chars)
    monkeypatch.setattr(service, "_rebuild_global_checkpoints", rebuild)
    monkeypatch.setattr(editor.preview, "set_project", bind)
    monkeypatch.setattr(project, "collect_all_global_timestamp_ms_with_chars", collect)
    window = SimpleNamespace(
        _store=editor._store, _timing_service=service,
        _command_manager=service.command_manager, _update_title=MagicMock(),
    )
    editor._store.load_project(project)
    MainWindow._on_data_changed(window, "project")
    rebuild.assert_called_once()
    bind.assert_called_once_with(project)
    assert project.get_selected_checkpoint() == project.active_track.cursor
    assert editor.preview.timing_position() == project.active_track.cursor[:2]
    collect.assert_not_called()
    assert not editor.timeline.waveform_display._handle_index
    assert editor._time_tags_update_timer.isActive()
    editor._update_time_tags_display()
    collect.assert_called_once()
    assert editor.timeline.waveform_display._handle_index


def test_rapid_switch_only_collects_tags_for_last_axis(editor, project, monkeypatch, qtbot):
    a, b = project.tracks
    editor.timeline.set_waveform_visible(True)
    editor._update_time_tags_display()
    display = editor.timeline.waveform_display
    assert display._time_tags[0].ts == 100
    collect = MagicMock(wraps=project.collect_all_global_timestamp_ms_with_chars)
    monkeypatch.setattr(project, "collect_all_global_timestamp_ms_with_chars", collect)
    for target in (b, a, b):
        editor.track_bar.select(target.id)
        assert not display._handle_index
        assert not display._time_tags
    collect.assert_not_called()
    qtbot.waitUntil(lambda: not editor._time_tags_update_timer.isActive())
    collect.assert_called_once()
    assert display._time_tags[0].ts == 10100


def test_hidden_waveform_switch_preserves_offset_and_recounts_equal_length_tracks(
    editor, project, monkeypatch, qtbot
):
    a, b = project.tracks
    project.global_offset_ms = 220
    b.sentences[1:] = [Sentence.from_text("新", s.singer_id) for s in b.sentences[1:]]
    b.visible = False
    editor._store.load_project(project)
    assert editor._status_timed_total == len(a.sentences) == len(b.sentences)
    editor.timeline.set_waveform_visible(False)
    collect = MagicMock(wraps=project.collect_all_global_timestamp_ms_with_chars)
    monkeypatch.setattr(project, "collect_all_global_timestamp_ms_with_chars", collect)
    editor.track_bar.select(b.id)
    assert editor._status_timed_total == 1
    qtbot.waitUntil(lambda: not editor._time_tags_update_timer.isActive())
    collect.assert_not_called()
    editor.timeline.set_waveform_visible(True)
    collect.assert_called_once()
    assert editor.timeline.waveform_display._time_tags[0].ts == 10100 + 220


def test_hidden_fulltext_coalesces_project_and_axis_changes(project, monkeypatch, qtbot):
    store = ProjectStore()
    page = RubyInterface()
    qtbot.addWidget(page)
    page.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    page.set_store(store)
    render = MagicMock(wraps=page._lines_to_text)
    monkeypatch.setattr(page, "_lines_to_text", render)
    store.load_project(project)
    project.select_track(project.tracks[1].id)
    store.data_changed.emit("tracks")
    store.data_changed.emit("lyrics")
    assert not page.is_dirty()
    render.assert_not_called()
    page.show()
    render.assert_called_once()
    assert "風" in page.text_edit.toPlainText()
    project.select_track(project.tracks[0].id)
    store.data_changed.emit("tracks")
    assert "春" in page.text_edit.toPlainText()
    page.hide()
    store.data_changed.emit("rubies")
    page.set_project(project)
    render.reset_mock()
    page.show()
    render.assert_not_called()


def test_async_save_and_window_rebinding_restore_per_track_positions(
    editor, project, tmp_path
):
    store = editor._store
    service = editor._timing_service
    a, b = project.tracks
    editor.track_bar.select(b.id, 2, 1)
    editor.track_bar.toggle(a.id)
    path = tmp_path / "cursor.sug"
    completed = []
    store.save_finished.connect(completed.append)
    assert store.save(str(path))
    for _ in range(500):
        if completed:
            break
        QTest.qWait(10)
    assert completed == [str(path)]
    loaded = SugProjectParser.load(str(path))
    store.load_project(loaded, str(path))
    window = SimpleNamespace(
        _store=store,
        _timing_service=service,
        _command_manager=service.command_manager,
        _update_title=MagicMock(),
    )
    MainWindow._on_data_changed(window, "project")
    pos = service.get_current_position()
    assert (pos.line_idx, pos.char_idx) == (2, 1)
    assert (editor.preview._current_line_idx, editor.preview._current_char_idx) == (
        2,
        1,
    )
    assert loaded.active_track_id == b.id
    assert not loaded.track_by_id(a.id).visible
    assert not store.dirty


def test_embedded_group_operations_use_editor_history(qapp, project):
    from PyQt6.QtWidgets import QWidget

    host = QWidget()
    host._timing_service = MagicMock()
    sug = QWidget(host)
    service = TimingService(MagicMock(), CommandManager())
    service.set_project(project)
    sug._timing_service = service
    page = ExportInterface(sug, embedded=True)
    page.set_project(project)
    a, b = project.tracks
    panel = page.track_panel
    panel.select("active")
    panel.split()
    assert len(a.axis_groups) == 3 and not b.axis_groups
    panel.select("all")
    panel.copy_to_checked(a)
    panel.set_primary(b.id)
    assert len(b.axis_groups) == 3 and a.axis_groups[0].id != b.axis_groups[0].id
    assert service.command_manager.get_undo_stack_size() == 3
    assert project.primary_track_id == b.id
    service.undo()
    assert project.primary_track_id == a.id
    service.undo()
    assert not b.axis_groups and len(a.axis_groups) == 3
    service.undo()
    assert not a.axis_groups
    host._timing_service.command_manager.execute.assert_not_called()
    host.deleteLater()


def test_reference_uses_ruby_size_and_click_target_after_font_change(editor, project):
    view = editor.preview
    a, b = project.tracks
    for size in (8, 13):
        view.set_font_sizes(18, 24, ruby_size=size)
        view.grab()
        assert view._font_reference.pointSizeF() == view._font_ruby.pointSizeF() == size
        assert view._fm_reference.height() == view._fm_ruby.height()
        assert view._fm_reference.height() < view._fm_context.height()
        hit = next(
            rect
            for rect, tid, row, char in view._reference_hits
            if tid == b.id and row == 0 and char == 1
        )
        assert hit.height() == view._fm_ruby.height()
    QTest.mouseClick(view, Qt.MouseButton.LeftButton, pos=hit.center())
    assert project.active_track is b
    assert view._reference_tracks == [a] and view._focus_char_idx == 1


def test_delete_last_visible_track_reveals_remaining_and_restores_with_undo(
    editor, project, monkeypatch
):
    a, b = project.tracks
    bar = editor.track_bar
    click_eye(bar.tabs, 1)
    assert not b.visible
    monkeypatch.setattr(
        "strange_uta_game.frontend.editor.timing.track_bar.message_question",
        lambda *args, **kwargs: True,
    )
    QTest.mouseClick(bar.delete_button, Qt.MouseButton.LeftButton)
    assert project.tracks == [b] and project.active_track is b and b.visible
    assert project.primary_track_id == b.id and not bar.delete_button.isVisible()
    bar.remove(b.id)
    assert project.tracks == [b]
    editor._on_undo()
    assert project.tracks == [a, b] and not b.visible
    assert project.active_track is a and project.primary_track_id == a.id
    assert bar.delete_button.isVisible()
    editor._on_redo()
    assert project.tracks == [b] and b.visible and not bar.delete_button.isVisible()


def test_generate_romaji_from_source_in_preview_and_undo(editor, project, monkeypatch):
    from qfluentwidgets import RoundMenu

    bar = editor.track_bar
    source = project.active_track
    row = Sentence.from_text("風の　音", project.singers[0].id)
    for ch, parts, times in zip(
        row.characters,
        (("か", "ぜ"), (), (), ("お", "と")),
        ([0, 140], [300], [], [530, 660]),
    ):
        ch.check_count = len(times)
        if parts:
            ch.ruby = Ruby([RubyPart(p) for p in parts])
        for time in times:
            ch.add_timestamp(time)
    row.characters[-1].set_sentence_end_ts(800)
    source.sentences = [row]
    saved = deepcopy(row)
    menus = []
    monkeypatch.setattr(RoundMenu, "exec", lambda menu, *_: menus.append(menu))
    QTest.mouseClick(bar.add, Qt.MouseButton.LeftButton)
    submenu = next(
        sub
        for sub in menus[0].findChildren(RoundMenu)
        if sub.title() == "基于当前轴创建"
    )
    next(
        action for action in submenu.actions() if action.text() == "从注音生成罗马音"
    ).trigger()
    QTest.keyClick(bar.edit, Qt.Key.Key_Escape)
    editor.preview.grab()
    result = project.active_track
    assert result is not source and result.sentences[0].text.lower() == "kazeno　oto"
    assert editor._timing_service.get_progress()[1] == 6
    assert [
        c.all_timestamps
        for c in result.sentences[0].characters
        if c.total_timing_points
    ] == [[0], [140], [300], [530], [660], [800]]
    assert source.sentences == [saved]
    editor._on_undo()
    assert project.active_track is source and result not in project.tracks
    editor._on_redo()
    assert (
        project.active_track is result and editor._timing_service.get_progress()[1] == 6
    )


def test_compact_references_follow_ink_not_line_spacing(editor, project):
    view, bar = editor.preview, editor.track_bar
    top, edit = project.tracks
    bottom = LyricTrack(name="读音", sentences=deepcopy(top.sentences))
    project.tracks.append(bottom)
    edit.sentences[1].characters[0].set_ruby(Ruby([RubyPart("かぜ")]))
    bar.select(edit.id, 1, 0)
    view._scroll_to_line(1)

    def gaps(factor):
        view.set_font_sizes(18, 22, ruby_size=10, cp_size=10, line_height_factor=factor)
        view.grab()
        assert view._row_pitch() == pytest.approx(view._stack_height() * factor)
        refs = {(tid, i): rect for rect, tid, i, ci in view._reference_hits if ci == 0}
        body = {i: rect for rect, i, ci in view._char_hitboxes if ci == 0}
        assert refs[top.id, 0].bottom() + 1 == body[0].top()
        # 只有这一行有注音，给注音框留足空间。
        assert refs[top.id, 1].bottom() < body[1].top() - view._fm_ruby.height()
        for i in (0, 1):
            assert refs[bottom.id, i].top() > body[i].bottom()
            for rect, row, _, _ in view._checkpoint_hitboxes:
                if row == i:
                    assert refs[bottom.id, i].top() > rect.bottom()
        assert refs[bottom.id, 0].bottom() < refs[top.id, 1].top()
        return (
            body[1].top() - refs[top.id, 1].bottom(),
            refs[bottom.id, 1].top() - body[1].bottom(),
            refs[top.id, 1].top() - refs[bottom.id, 0].bottom(),
        )

    compact, loose = gaps(1.1), gaps(1.55)
    assert compact[:2] == loose[:2] and loose[2] > compact[2]


def test_pending_track_input_enter_split_cancel_and_save(editor, project, tmp_path):
    bar, entry = editor.track_bar, editor.track_input
    bar.create("times")
    QTest.keyClick(bar.edit, Qt.Key.Key_Escape)
    target = project.active_track
    assert entry.begin()
    entry.setText("清风")
    QTest.keyClick(entry, Qt.Key.Key_Return)
    assert target.sentences[0].text == "清风"
    assert row_times(target.sentences[0]) == (100, 850)
    assert entry._target[3] == 1
    entry.setText("星🌙光")
    assert entry.font().pointSizeF() == editor.preview._font_current.pointSizeF()
    entry.setCursorPosition(3)
    QTest.keyClick(entry, Qt.Key.Key_Return)
    assert [row.text for row in target.sentences] == ["清风", "星🌙", "光"]
    assert (editor.preview._focus_line_idx, editor.preview._focus_char_idx) == (2, 0)
    assert row_times(target.sentences[1]) == (1100, 1850)
    assert row_times(target.sentences[2]) == (2100, 2850)
    editor._on_undo()
    editor.preview._scroll_to_line(1)
    assert entry.begin()
    entry.setText("临时")
    QTest.keyClick(entry, Qt.Key.Key_Escape)
    assert not entry.text() and not target.sentences[1].characters
    assert entry.begin()
    entry.setText("未失焦也可保存")
    assert editor.has_pending_track_edits()
    path = tmp_path / "pending.sug"
    done = []
    editor._store.save_finished.connect(done.append)
    assert editor._store.save(str(path))
    for _ in range(500):
        if done:
            break
        QTest.qWait(10)
    assert done == [str(path)]
    read = SugProjectParser.load(str(path))
    assert (
        read.active_track_id == target.id and read.sentences[1].text == "未失焦也可保存"
    )
    assert not editor._store.dirty and not editor.has_pending_track_edits()


def test_pending_lyrics_are_committed_before_switch_or_handoff(editor, project):
    a, b = project.tracks
    bar, entry = editor.track_bar, editor.track_input
    bar.create("empty")
    QTest.keyClick(bar.edit, Qt.Key.Key_Escape)
    target = project.active_track
    assert entry.begin()
    entry.setText("交接")
    payload = MainWindow.export_to_next_payload(SimpleNamespace(_store=editor._store))
    assert payload["project"].sentences[0].text == "交接"
    editor.preview._scroll_to_line(1)
    assert entry.begin()
    entry.setText("保留")
    bar.select(b.id)
    assert [row.text for row in target.sentences] == ["交接", "保留"]
    assert project.active_track is b and len(a.sentences) == 3


def test_timestamp_undo_across_tracks_returns_to_the_edited_beat(editor, project, monkeypatch):
    bar = editor.track_bar
    service = editor._timing_service
    a, b = project.tracks
    bar.select(a.id, 1, 1)
    service.on_key_changed(1400, "pressed")
    QApplication.processEvents()
    assert a.sentences[1].characters[1].timestamps == [1400]
    assert service.get_current_position().char_idx == 2
    bar.select(b.id, 2, 0)
    service.move_to_checkpoint(2, 1)
    QApplication.processEvents()
    rebuild = MagicMock(wraps=service._rebuild_global_checkpoints)
    collect = MagicMock(wraps=project.collect_all_global_timestamp_ms_with_chars)
    monkeypatch.setattr(service, "_rebuild_global_checkpoints", rebuild)
    monkeypatch.setattr(project, "collect_all_global_timestamp_ms_with_chars", collect)
    editor._on_undo()
    rebuild.assert_called_once()
    collect.assert_not_called()
    assert editor._time_tags_update_timer.isActive()
    assert project.active_track is a
    assert not a.sentences[1].characters[1].timestamps
    assert (editor.preview._current_line_idx, editor.preview._current_char_idx) == (
        1,
        1,
    )
    assert service.get_current_position().char_idx == 1
    assert b.cursor[:2] == (2, 1)
    bar.select(b.id)
    rebuild.reset_mock()
    editor._on_redo()
    rebuild.assert_called_once()
    collect.assert_not_called()
    assert editor._time_tags_update_timer.isActive()
    assert project.active_track is a
    assert a.sentences[1].characters[1].timestamps == [1400]
    assert (editor.preview._current_line_idx, editor.preview._current_char_idx) == (
        1,
        2,
    )
    assert service.get_current_position().char_idx == 2


def test_multiline_paste_on_empty_row_preserves_blank_lines_and_spacing(
    editor, project, monkeypatch
):
    from strange_uta_game.frontend.editor.timing import track_input as module

    bar, entry = editor.track_bar, editor.track_input
    bar.create("times")
    QTest.keyClick(bar.edit, Qt.Key.Key_Escape)
    assert entry.begin()
    text = "  第一行　\r\n\r\n第三行　 \n末行"
    monkeypatch.setattr(
        module,
        "QApplication",
        SimpleNamespace(clipboard=lambda: SimpleNamespace(text=lambda: text)),
    )
    QTest.keyClick(entry, Qt.Key.Key_V, Qt.KeyboardModifier.ControlModifier)
    assert [r.text for r in project.sentences] == [
        "  第一行　",
        "",
        "第三行　 ",
        "末行",
    ]
    assert [row_times(r) for r in project.sentences] == [
        (100, 850),
        (1100, 1850),
        (2100, 2850),
        (None, None),
    ]
    editor._on_undo()
    assert len(project.sentences) == 3 and all(not r.text for r in project.sentences)


@pytest.mark.parametrize("with_reference_ruby", [False, True])
def test_large_context_font_keeps_adjacent_lyric_groups_separate(
    editor, project, with_reference_ruby
):
    view, bar = editor.preview, editor.track_bar
    project.tracks.append(
        LyricTrack(name="读音", sentences=deepcopy(project.sentences))
    )
    for track in project.tracks:
        for row in track.sentences:
            row.characters[0].set_ruby(Ruby([RubyPart("はる")]))
    bar.select(project.tracks[1].id, 1, 0)
    if with_reference_ruby:
        bar._toggle_ruby()
    view.set_font_sizes(27, 14, ruby_size=10, line_height_factor=0.85)
    view._scroll_to_line(1)
    view.grab()
    assert view._row_pitch() >= view._stack_height()
    refs = {(tid, row): rect for rect, tid, row, ch in view._reference_hits if ch == 0}
    top, _, bottom = project.tracks
    for i in (0, 1):
        assert refs[bottom.id, i].bottom() < refs[top.id, i + 1].top()


def test_derived_tracks_stay_on_source_line_and_matching_beat(editor, project):
    bar = editor.track_bar
    lead = project.active_track
    char = lead.sentences[1].characters[0]
    char.check_count = 2
    char.ruby = Ruby([RubyPart("な"), RubyPart("つ")])
    char.add_timestamp(1250)
    bar.select(lead.id, 1, 0)
    editor._timing_service.move_to_checkpoint(1, 0, 1)
    QApplication.processEvents()
    bar.create("romaji")
    QTest.keyClick(bar.edit, Qt.Key.Key_Escape)
    assert project.sentences[1].text.lower().startswith("natsu")
    assert project.active_track.cursor == (1, 2, 0)
    assert editor._timing_service.get_current_position().char_idx == 2
    bar.create("times")
    QTest.keyClick(bar.edit, Qt.Key.Key_Escape)
    assert project.active_track.cursor == (1, 0, 0)
    editor._insert_line_break_at_current()
    entry = editor.track_input
    assert entry._target[3] == 1
    QTest.keyClicks(entry, "summer")
    QTest.keyClick(entry, Qt.Key.Key_Return)
    assert project.sentences[1].text == "summer"
    QTest.keyClick(entry, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
    assert not project.sentences[1].characters
    assert row_times(project.sentences[1]) == (1100, 1850)
