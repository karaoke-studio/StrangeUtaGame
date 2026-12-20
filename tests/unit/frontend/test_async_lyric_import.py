"""用真实 Qt 事件循环验证导入和后续注音的线程边界及迟到结果。"""

import json
from pathlib import Path
from threading import Event, get_ident
from unittest.mock import Mock

import pytest
from PyQt6 import sip
from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import QWidget

from strange_uta_game.backend.application import (
    CommandManager,
    ProjectImportService,
    TimingService,
)
from strange_uta_game.backend.application.commands.sentence_snapshot import (
    SentenceSnapshotCommand,
)
from strange_uta_game.backend.domain import Project, Sentence
from strange_uta_game.backend.infrastructure.persistence.sug_io import SugProjectParser
from strange_uta_game.frontend.editor import EditorInterface, timing_interface
from strange_uta_game.frontend.editor.timing import (
    file_loader,
    lyric_loader,
    task_runner,
)
from strange_uta_game.frontend.main_window import MainWindow
from strange_uta_game.frontend.project_store import ProjectStore
from strange_uta_game.frontend.workers import RubyAnalyzeWorker

TTML = Path(__file__).resolve().parents[2] / "fixtures" / "ttml" / "sug_roundtrip.ttml"


@pytest.fixture
def loader(qapp, monkeypatch):
    editor = QWidget()
    editor._project = Project()
    editor._store = editor._timing_service = None
    editor._reapply_global_offset = Mock()
    editor.refresh_lyric_display = Mock()
    monkeypatch.setattr(file_loader, "InfoBar", Mock())
    monkeypatch.setattr(file_loader, "StateToolTip", Mock())
    monkeypatch.setattr(file_loader, "message_choice", Mock(return_value=0))
    yield file_loader.FileLoader(editor)
    if not sip.isdeleted(editor):
        editor.deleteLater()


@pytest.mark.parametrize("source", ["file", "text"])
@pytest.mark.parametrize("switch_project", [False, True])
def test_parse_off_ui_thread_and_apply_only_to_original_project(
    loader, source, switch_project, qtbot, monkeypatch,
):
    project = loader._project
    original = project.get_default_singer()
    parse = lyric_loader.parse_lyric_content
    detect = lyric_loader.detect_lyric_format
    release = Event()
    ui_tick = Event()
    worker_threads = []
    detection_threads = []
    refresh_threads = []

    def detect_in_worker(content):
        detection_threads.append(get_ident())
        return detect(content)

    def delayed(*args, **kwargs):
        worker_threads.append(get_ident())
        assert release.wait(5)
        return parse(*args, **kwargs)

    monkeypatch.setattr(lyric_loader, "parse_lyric_content", delayed)
    monkeypatch.setattr(lyric_loader, "detect_lyric_format", detect_in_worker)
    loader._editor.refresh_lyric_display.side_effect = lambda: refresh_threads.append(get_ident())
    complete = Mock()
    monkeypatch.setattr(loader, "_notify_ttml_import_finished", complete)
    try:
        if source == "file":
            loader.load_lyrics(str(TTML))
        else:
            loader.load_lyrics_from_text(TTML.read_text(encoding="utf-8"))
        QTimer.singleShot(0, ui_tick.set)
        qtbot.waitUntil(lambda: bool(worker_threads) and ui_tick.is_set())
        assert worker_threads[0] != get_ident()
        assert not project.sentences and original.is_placeholder
        assert not complete.called
        if switch_project:
            loader._editor._project = Project()
    finally:
        release.set()
        qtbot.waitUntil(lambda: loader._lyric_thread is None)

    assert detection_threads == worker_threads
    complete.assert_called_once()
    assert complete.call_args.args[0] is not switch_project
    if switch_project:
        assert not project.sentences and original.is_placeholder
        assert not loader._project.sentences and not refresh_threads
    else:
        assert len(project.sentences) == 6 and len(project.singers) == 3
        assert project.get_default_singer() is original
        assert original.name == "初音ミク"
        assert set(refresh_threads) == {get_ident()}


def test_rejected_text_cannot_consume_pending_host_ttml_signal(loader, qtbot):
    host = loader._editor
    host.editorInterface = host
    host._file_loader = loader
    host.ttml_import_finished = Mock()
    host.switchTo = Mock()

    assert MainWindow.import_ttml_from_text(host, TTML.read_text(encoding="utf-8"))
    assert not MainWindow.import_lyrics_from_text(host, "第二份歌词")
    assert not loader.load_lyrics_from_text("")
    host.ttml_import_finished.emit.assert_not_called()
    assert host._pending_ttml_import
    qtbot.waitUntil(lambda: loader._lyric_thread is None)
    host.ttml_import_finished.emit.assert_called_once()
    assert host.ttml_import_finished.emit.call_args.args[0] is True
    assert not host._pending_ttml_import
    assert len(loader._project.sentences) == 6


def test_failed_parse_can_retry_without_replacing_current_lyrics(loader, qtbot, monkeypatch):
    project = loader._project
    project.add_sentence(Sentence.from_text("原歌词", project.get_default_singer().id))
    complete = Mock()
    monkeypatch.setattr(loader, "_notify_ttml_import_finished", complete)
    content = TTML.read_text(encoding="utf-8")
    with monkeypatch.context() as patch:
        patch.setattr(lyric_loader, "parse_lyric_content", Mock(side_effect=ValueError("bad")))
        assert loader.load_lyrics_from_text(content)
        qtbot.waitUntil(lambda: loader._lyric_thread is None)
    assert project.sentences[0].text == "原歌词"
    complete.assert_called_once_with(False, "bad")
    assert loader.load_lyrics_from_text(content)
    qtbot.waitUntil(lambda: loader._lyric_thread is None)
    assert len(project.sentences) == 6
    assert complete.call_count == 2 and complete.call_args.args[0] is True


def test_pasted_sug_still_loads_synchronously(loader):
    project = Project()
    project.add_sentence(Sentence.from_text("粘贴", project.get_default_singer().id))
    loader._editor.set_project = Mock()
    loader._editor._get_setting_interface = lambda: None
    assert loader.load_lyrics_from_text(json.dumps(SugProjectParser.serialize(project)))
    assert loader._lyric_thread is None
    assert loader._editor.set_project.call_args.args[0].sentences[0].text == "粘贴"


def test_replacing_lyrics_discards_old_undo_and_redo_only_after_success(loader, qtbot):
    project = loader._project
    singer_id = project.get_default_singer().id
    history = CommandManager()
    loader._editor._timing_service = TimingService(Mock(), history)
    for text in ("原歌词", "旧的修改"):
        history.execute(SentenceSnapshotCommand(
            project, project.sentences, [Sentence.from_text(text, singer_id)], text,
        ))
    history.undo()
    loader._apply_lyrics_result([], False, [], {})
    assert history.can_undo() and history.can_redo()
    assert project.sentences[0].text == "原歌词"

    loader.load_lyrics_from_text(TTML.read_text(encoding="utf-8"))
    qtbot.waitUntil(lambda: loader._lyric_thread is None)
    assert not history.can_undo() and not history.can_redo()
    history.undo()
    history.redo()
    assert len(project.sentences) == 6


@pytest.mark.parametrize("when", ["completion", "choice"])
def test_reentrant_host_switch_does_not_analyze_new_project(loader, when, monkeypatch):
    def switch(*args, **kwargs):
        loader._editor._project = Project()
        return 1

    loader._editor._auto_analyze_rubies = Mock()
    if when == "completion":
        monkeypatch.setattr(loader, "_notify_ttml_import_finished", switch)
    else:
        file_loader.message_choice.side_effect = switch
    line = Sentence.from_text("歌", loader._project.get_default_singer().id)
    loader._apply_lyrics_result([line], False, [], {"prompt_ruby_choice": True})
    assert not loader._project.sentences
    loader._editor._auto_analyze_rubies.assert_not_called()
    assert file_loader.message_choice.called == (when == "choice")


def test_host_can_destroy_editor_from_completion_callback(loader, qtbot, monkeypatch):
    editor = loader._editor
    baseline = task_runner.running_tasks()
    signals = []

    def destroy(success, message):
        signals.append(success)
        sip.delete(editor)

    monkeypatch.setattr(loader, "_notify_ttml_import_finished", destroy)
    assert loader.load_lyrics_from_text(TTML.read_text(encoding="utf-8"))
    qtbot.waitUntil(lambda: sip.isdeleted(editor))
    qtbot.waitUntil(lambda: task_runner.running_tasks() <= baseline)
    assert signals == [True]
    file_loader.message_choice.assert_not_called()


@pytest.mark.parametrize("replacement", ["project", "lyrics"])
def test_auto_ruby_ignores_late_snapshot_and_analyzes_latest_import(
    qtbot, monkeypatch, replacement,
):
    monkeypatch.setattr(EditorInterface, "_init_keysound", lambda self: None)
    monkeypatch.setattr(timing_interface, "InfoBar", Mock())
    monkeypatch.setattr(timing_interface, "StateToolTip", Mock())
    editor = EditorInterface()
    qtbot.addWidget(editor)
    store = ProjectStore(editor)
    editor.set_store(store)
    first = Project()
    first.add_sentence(Sentence.from_text("旧歌词", first.get_default_singer().id))
    store.load_project(first)
    release = Event()
    calls = []
    applied = []

    def delayed(worker):
        line = worker._project.sentences[0]
        calls.append((line.text, get_ident()))
        if not release.wait(5):
            worker.error.emit("timeout")
            return
        line.song_part = "Verse"
        worker.finished.emit(worker._project, 0)

    monkeypatch.setattr(RubyAnalyzeWorker, "run", delayed)
    store.data_changed.connect(
        lambda change: applied.append((store.project.sentences[0].text, get_ident()))
        if change == "rubies" else None
    )
    try:
        editor._auto_analyze_rubies(only_noruby=True, auto_detect_chinese=True)
        qtbot.waitUntil(lambda: bool(calls))
        if replacement == "project":
            store.load_project(Project())
        for text in ("过渡歌词", "新歌词"):
            line = Sentence.from_text(text, store.project.get_default_singer().id)
            ProjectImportService.apply_parsed_lyrics(store.project, [line], [], {})
            editor._auto_analyze_rubies(only_noruby=True, auto_detect_chinese=True)
        assert [call[0] for call in calls] == ["旧歌词"]
    finally:
        release.set()
        qtbot.waitUntil(lambda: not editor.is_ruby_analysis_in_progress())
    assert [call[0] for call in calls] == ["旧歌词", "新歌词"]
    assert all(thread != get_ident() for _, thread in calls)
    assert applied == [("新歌词", get_ident())]
    assert store.project.sentences[0].song_part == "Verse"


@pytest.mark.parametrize("switch_project", [False, True])
def test_async_project_read_and_write(loader, qtbot, monkeypatch, tmp_path, switch_project):
    store = ProjectStore(loader._editor)
    project = loader._project
    line = Sentence.from_text("写盘前", project.get_default_singer().id)
    project.add_sentence(line)
    store.load_project(project)
    store.notify("lyrics")
    path = str(tmp_path / "song.sug")
    write = SugProjectParser.write
    read = SugProjectParser.load_with_extras
    started = []
    release = Event()

    def delayed(action):
        def run(*args, **kwargs):
            started.append(get_ident())
            assert release.wait(5)
            return action(*args, **kwargs)
        return staticmethod(run)

    monkeypatch.setattr(SugProjectParser, "write", delayed(write))
    monkeypatch.setattr(SugProjectParser, "load_with_extras", delayed(read))
    try:
        assert store.save(path)
        qtbot.waitUntil(lambda: len(started) == 1)
        assert started[0] != get_ident()
        line.song_part = "写盘中改动"
        store.notify("lyrics")
    finally:
        release.set()
        qtbot.waitUntil(lambda: store._save_thread is None)
    assert store.dirty and store.save_path == path

    release.clear()
    applied = []
    loader._editor.set_project = lambda p: applied.append((p, get_ident()))
    monkeypatch.setattr(loader, "_record_recent_project", Mock())
    monkeypatch.setattr(loader, "_apply_project_extras", Mock())
    complete = Mock()
    try:
        loader.load_project(path, check_unsaved=False, on_success=complete)
        qtbot.waitUntil(lambda: len(started) == 2)
        assert started[1] != get_ident()
        assert not applied
        if switch_project:
            loader._editor._project = Project()
    finally:
        release.set()
        qtbot.waitUntil(lambda: loader._loading_thread is None)
    if switch_project:
        assert not applied and not complete.called
        loader._apply_project_extras.assert_not_called()
    else:
        [(loaded, thread)] = applied
        assert thread == get_ident()
        assert loaded.sentences[0].text == "写盘前" and not loaded.sentences[0].song_part
        complete.assert_called_once_with(loaded, path)


def test_destroy_editor_while_parsing_drops_callbacks(qtbot, monkeypatch, loader):
    started = Event()
    release = Event()
    baseline = task_runner.running_tasks()
    project = loader._project

    def delayed(*args, **kwargs):
        started.set()
        release.wait(5)
        raise ValueError("迟到的错误")

    monkeypatch.setattr(lyric_loader, "parse_lyric_content", delayed)
    try:
        loader.load_lyrics_from_text("歌词")
        qtbot.waitUntil(started.is_set)
        with qtbot.waitSignal(loader._editor.destroyed):
            loader._editor.deleteLater()
    finally:
        release.set()
        qtbot.waitUntil(lambda: task_runner.running_tasks() <= baseline)
    assert not project.sentences
    file_loader.InfoBar.error.assert_not_called()
