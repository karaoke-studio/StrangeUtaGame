"""FileLoader 加载守卫回归测试（bug 审查 A5/A6/A13）。

- A5：视频提取线程防重入 + 完成/失败回调身份校验
- A6：load_lyrics 在途守卫 + 迟到歌词结果按提交时项目身份丢弃
- A13：视频临时音轨在换音频/载入完成时 best-effort 清理

媒体测试使用真实的 Qt 后台线程与可控的引擎桩。
"""

from __future__ import annotations

from threading import Event
from unittest.mock import Mock

import pytest
from PyQt6.QtCore import QObject, Qt

import strange_uta_game.frontend.editor.timing.file_loader as file_loader
from strange_uta_game.backend.domain import Project
from strange_uta_game.backend.infrastructure.audio import video_converter
from strange_uta_game.frontend.editor import EditorInterface
from strange_uta_game.frontend.editor.timing import task_runner
from strange_uta_game.frontend.editor.timing.file_loader import FileLoader


class _Store:
    def __init__(self):
        self.working_dir = ""
        self.dirty = False

    def set_working_dir(self, path):
        self.working_dir = path

    def set_original_media_path(self, path):
        pass

    def set_audio_path(self, path):
        pass


class _Editor:
    def __init__(self):
        self._project = None
        self._store = _Store()
        self._timing_service = None
        self._audio_file_path = None
        self.keysound_reloads = 0

    @staticmethod
    def tr(text):
        return text

    def window(self):
        return object()  # 无 _refresh_frameless → 刷新通知安全跳过

    def _reload_keysound_after_audio(self):
        self.keysound_reloads += 1


class _InfoBarSpy:
    """拦截 InfoBar 弹窗（假 editor 不是 QWidget，弹窗必崩）。"""

    def __init__(self):
        self.calls = []

    def __getattr__(self, name):
        def _record(*args, **kwargs):
            self.calls.append(name)

        return _record


class _Timeline:
    def set_audio_name(self, name):
        self.name = name


def _make_loader(monkeypatch):
    editor = _Editor()
    loader = FileLoader(editor)
    spy = _InfoBarSpy()
    monkeypatch.setattr(file_loader, "InfoBar", spy)
    return loader, editor, spy


# ── A5：视频提取线程防重入 ──


def test_video_load_reentry_guard_short_circuits(monkeypatch):
    """媒体加载进行中的重复请求不创建新线程。"""
    loader, editor, _ = _make_loader(monkeypatch)
    monkeypatch.setattr(file_loader, "is_ffmpeg_available", lambda: True)
    loader._media_worker = Mock(cancelled=False)

    loader._load_video_as_audio("some.mp4")

    # 未进入 FFmpeg 检查后的任何创建逻辑（状态提示未创建）
    assert loader._media_tooltip is None
    assert editor._audio_file_path is None


class _MediaEditor(QObject):
    load_audio = EditorInterface.load_audio
    release_resources = EditorInterface.release_resources
    _clear_audio_state = EditorInterface._clear_audio_state

    def __init__(self):
        super().__init__()
        self._file_loader = FileLoader(self)
        self._project = Project()
        self._store = Mock(audio_path=None, original_media_path=None)
        self._timing_service = Mock()
        self._keysound_player = self._metronome = self._metronome_player = None
        self._position_poll_timer = Mock()
        self._reset_playback_range = Mock()
        self.transport, self.timeline, self.preview = Mock(), Mock(), Mock()
        self._on_audio_loaded, self._on_audio_load_error = Mock(), Mock()
        self._file_loader._on_video_loaded = Mock()
        self._file_loader._on_video_error = Mock()


@pytest.fixture
def media_editor(qtbot, monkeypatch):
    monkeypatch.setattr(file_loader, "StateToolTip", Mock())
    monkeypatch.setattr(file_loader, "is_ffmpeg_available", lambda: True)
    monkeypatch.setattr(video_converter, "clear_extracted_cache", lambda: None)
    editor = _MediaEditor()
    baseline = task_runner.running_tasks()
    yield editor
    qtbot.waitUntil(lambda: task_runner.running_tasks() <= baseline)


@pytest.mark.parametrize("old_file", ["old.mp3", "old.mp4"])
@pytest.mark.parametrize("fail", [False, True])
def test_superseded_media_cannot_overwrite_new_project(
    qtbot, monkeypatch, media_editor, old_file, fail
):
    """旧项目加载未完成时切换，旧结果和错误均不回写，新任务待引擎释放后执行。"""
    editor = media_editor
    loader = editor._file_loader
    engine = editor._timing_service._audio_engine
    entered, resume = Event(), Event()

    def load(path, progress_cb):
        progress_cb("loading", 0.5)
        if path == old_file:
            entered.set()
            assert resume.wait(3)
            if fail:
                raise RuntimeError("obsolete")
        return path

    monkeypatch.setattr(video_converter, "extract_audio", load)
    engine.load.side_effect = load
    try:
        loader.load_media(old_file)
        qtbot.waitUntil(entered.is_set)
        editor._project = Project()
        editor._clear_audio_state()
        assert editor.load_audio("new.mp3")
        assert loader.loading_media_path == "new.mp3"
        assert engine.load.call_count == int(old_file.endswith(".mp3"))
        editor._timing_service.release.assert_not_called()
    finally:
        resume.set()
    qtbot.waitUntil(lambda: loader._media_worker is None)
    engine.release.assert_called_once()
    assert engine.load.call_args.args[0] == "new.mp3"
    assert engine.load.call_count == 1 + int(old_file.endswith(".mp3"))
    editor._on_audio_loaded.assert_called_once_with("new.mp3")
    editor._on_audio_load_error.assert_not_called()
    loader._on_video_loaded.assert_not_called()
    loader._on_video_error.assert_not_called()


@pytest.mark.parametrize("media", ["song.mp3", "song.mp4"])
def test_inflight_media_survives_lyrics_on_empty_project(
    qtbot, monkeypatch, media_editor, media
):
    editor = media_editor
    loader = editor._file_loader
    monkeypatch.setattr(video_converter, "extract_audio", lambda *a, **k: "temp.m4a")
    loader.load_media(media)
    assert loader._plan_audio_keep_for_open({"media_path": media})[0]
    assert not loader._plan_audio_keep_for_open({"media_path": "other.mp3"})[0]
    assert loader._prepare_fresh_project_for_lyrics()
    assert editor._preserve_audio_on_project_load
    qtbot.waitUntil(lambda: loader._media_worker is None)
    if media.endswith(".mp4"):
        loader._on_video_loaded.assert_called_once_with("temp.m4a", media)
    else:
        editor._on_audio_loaded.assert_called_once_with(media)


def test_destroying_editor_cancels_load_and_releases_engine(qtbot, media_editor):
    """宿主直接销毁编辑器时，后台任务自行收尾，不再调用 UI。"""
    entered, resume = Event(), Event()
    engine = media_editor._timing_service._audio_engine

    def load(*args, **kwargs):
        entered.set()
        assert resume.wait(3)

    engine.load.side_effect = load
    try:
        assert media_editor.load_audio("old.mp3")
        worker = media_editor._file_loader._media_worker
        qtbot.waitUntil(entered.is_set)
        media_editor.deleteLater()
        qtbot.waitUntil(lambda: worker.cancelled)
    finally:
        resume.set()
    qtbot.waitUntil(lambda: engine.release.called)
    media_editor._on_audio_loaded.assert_not_called()


def test_close_discards_pending_result_and_queued_media(qtbot, media_editor, monkeypatch):
    """完成已入队但 UI 尚未消费时切换项目，随后直接关闭，不得启动后续请求。"""
    result_ready = Event()
    start = task_runner.start_task

    def watch_result(owner, worker, **kwargs):
        worker.finished.connect(result_ready.set, Qt.ConnectionType.DirectConnection)
        return start(owner, worker, **kwargs)

    monkeypatch.setattr(task_runner, "start_task", watch_result)
    assert media_editor.load_audio("old.mp3")
    # 暂不处理 UI 排队信号，精确制造解码已完成但尚未回写的窗口。
    assert result_ready.wait(3)
    media_editor._clear_audio_state()
    media_editor._timing_service.release.assert_called_once()
    assert media_editor.load_audio("next.mp3")
    media_editor.release_resources()
    qtbot.waitUntil(lambda: not media_editor._audio_loading)
    media_editor._timing_service._audio_engine.load.assert_called_once()
    media_editor._on_audio_loaded.assert_not_called()


# ── A6：load_lyrics 在途守卫 + 身份校验 ──


def test_load_lyrics_ignored_while_parse_in_flight(monkeypatch):
    """已有歌词解析在途时 load_lyrics 必须忽略请求，不再替换项目。"""
    loader, editor, _ = _make_loader(monkeypatch)
    loader._lyric_thread = object()  # 模拟解析在途
    prepared = []
    monkeypatch.setattr(
        loader, "_prepare_fresh_project_for_lyrics", lambda **kw: prepared.append(1) or True
    )

    loader.load_lyrics("some.lrc", check_unsaved=False)

    assert prepared == []  # 未走到准备全新项目


def test_load_project_ignored_while_project_load_in_flight():
    """项目解析在途时再次 load_project 直接忽略（不创建状态提示）。"""
    loader = FileLoader(_Editor())
    loader._loading_thread = object()  # 模拟项目解析在途

    loader.load_project("some.sug", check_unsaved=False)

    assert loader._state_tooltip is None


def test_late_lyrics_result_dropped_when_project_changed(monkeypatch):
    """解析期间换了项目 → 迟到的歌词结果按身份校验丢弃，不覆盖新项目。"""
    loader, editor, _ = _make_loader(monkeypatch)
    project_at_submit = object()  # 提交时的项目（假对象即可比对身份）
    editor._project = object()    # 当前项目已切换
    loader._lyric_target_project = project_at_submit
    applied = []
    monkeypatch.setattr(loader, "_apply_lyrics_result", lambda *a: applied.append(a))

    result = {"sentences": ["x"], "is_nicokara": False, "new_singers": [], "parse_meta": {}}
    loader._on_lyrics_parsed(result)

    assert applied == []


def test_lyrics_result_applied_when_project_unchanged(monkeypatch):
    loader, editor, _ = _make_loader(monkeypatch)
    project = object()
    editor._project = project
    loader._lyric_target_project = project
    applied = []
    monkeypatch.setattr(loader, "_apply_lyrics_result", lambda *a: applied.append(a))

    result = {"sentences": ["x"], "is_nicokara": False, "new_singers": [], "parse_meta": {}}
    loader._on_lyrics_parsed(result)

    assert len(applied) == 1


# ── A13：视频临时音轨清理 ──


def test_cleanup_temp_audio_deletes_file(tmp_path):
    loader = FileLoader(_Editor())
    temp = tmp_path / "extracted.m4a"
    temp.write_bytes(b"\x00" * 16)
    loader._temp_audio_path = str(temp)

    loader._cleanup_temp_audio()

    assert not temp.exists()
    assert loader._temp_audio_path is None


def test_cleanup_temp_audio_keeps_path_when_os_locked(tmp_path, monkeypatch):
    """Windows 下引擎占用句柄删除失败 → 保留路径留待下次重试。"""
    loader = FileLoader(_Editor())
    temp = tmp_path / "locked.m4a"
    temp.write_bytes(b"\x00" * 16)
    loader._temp_audio_path = str(temp)

    def _raise(self):
        raise OSError("file in use")

    monkeypatch.setattr(file_loader.Path, "unlink", _raise)

    loader._cleanup_temp_audio()

    assert loader._temp_audio_path == str(temp)  # 路径保留


def test_new_video_load_removes_previous_temp(tmp_path, monkeypatch):
    """加载完成回调会先清理上一条临时音轨，再记录新路径。"""
    loader, editor, _ = _make_loader(monkeypatch)
    old_temp = tmp_path / "old.m4a"
    old_temp.write_bytes(b"\x00" * 16)
    loader._temp_audio_path = str(old_temp)
    editor.timeline = _Timeline()
    new_temp = tmp_path / "new.m4a"
    new_temp.write_bytes(b"\x00" * 16)

    loader._on_video_loaded(str(new_temp), "some.mp4")

    assert not old_temp.exists()
    assert loader._temp_audio_path == str(new_temp)
    assert editor._audio_file_path == str(new_temp)


def test_switching_to_plain_audio_cleans_temp(tmp_path, monkeypatch):
    """拖入普通音频（换音频入口）时旧的视频临时音轨被清理。"""
    loader, editor, _ = _make_loader(monkeypatch)
    monkeypatch.setattr(
        file_loader, "classify_supported_file", lambda p: "audio"
    )
    old_temp = tmp_path / "old.m4a"
    old_temp.write_bytes(b"\x00" * 16)
    loader._temp_audio_path = str(old_temp)
    editor.loaded = []
    editor.load_audio = lambda p: editor.loaded.append(p)

    loader.handle_drop(str(tmp_path / "song.mp3"))

    assert not old_temp.exists()
    assert loader._temp_audio_path is None
    assert editor.loaded == [str(tmp_path / "song.mp3")]
