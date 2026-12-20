"""ProjectStore 保存守卫与闪退恢复的单元测试。

守护（03-bug审查报告 C1 / C5 / C10 / I11 / I7 相关修复）：
- save() 在同槽位保存在进行中被跳过时必须返回 False（跳过≠成功）
- 保存窗口期（序列化之后）的新编辑（edit_epoch 递增）不得被完成回调
  清掉 dirty —— 否则被误标"已保存"，关闭不再提示，静默丢改动
- load_project / close_project 先停在途保存线程，再清理临时文件
- 闪退恢复候选按 mtime 降序（多项目并存时恢复最近编辑的）
- 更改配置位置遗留的 legacy .temp 目录纳入恢复扫描
"""

from __future__ import annotations

import os
import threading

import pytest
from PyQt6 import sip
from PyQt6.QtCore import QThread

from strange_uta_game.backend.domain import Project, Sentence
from strange_uta_game.backend.infrastructure.persistence.sug_io import SugProjectParser
from strange_uta_game.frontend import project_store as project_store_module
from strange_uta_game.frontend import task_runner
from strange_uta_game.frontend.project_store import ProjectStore


@pytest.fixture(autouse=True)
def _qapp(qapp):
    # pytest-qt 的 qapp：保证是 QApplication（后续文件可能构造 widget）
    yield qapp


# 本文件创建的 store：测试结束后停掉其防抖/自动保存定时器，避免泄漏的
# QTimer 在后续测试的事件循环里触发 _do_periodic_save（_project 是假对象，
# 真实序列化会在 Qt 槽里抛异常，可能直接杀掉测试进程）。
_created_stores: list[ProjectStore] = []


@pytest.fixture(autouse=True)
def _stop_leaked_store_timers():
    yield
    for store in _created_stores:
        try:
            store._periodic_save_timer.stop()
            store._auto_save_timer.stop()
        except RuntimeError:
            pass
    _created_stores.clear()


def _make_store(save_path=None) -> ProjectStore:
    store = ProjectStore()
    store._project = object()  # 不需要真实 Project，仅做真值判断
    if save_path is not None:
        store._save_path = save_path
    _created_stores.append(store)
    return store


class TestSaveSlotGuards:
    def test_save_returns_false_without_project(self):
        assert ProjectStore().save() is False

    def test_save_returns_false_when_slot_busy(self):
        """同槽位已有保存在进行中：跳过必须返回 False（C5）。"""
        store = _make_store()
        busy = QThread()
        busy.start()
        store._save_thread = busy
        try:
            assert store.save() is False
        finally:
            busy.quit()
            busy.wait(3000)

    def test_save_returns_true_and_launches_thread(self, tmp_path, monkeypatch):
        store = _make_store(str(tmp_path / "song.sug"))
        monkeypatch.setattr(
            project_store_module.SugProjectParser, "serialize", lambda *a, **k: {}
        )
        release = threading.Event()
        monkeypatch.setattr(
            project_store_module.ProjectSaveWorker, "run",
            lambda self: release.wait(5),
        )
        try:
            assert store.save() is True
            assert store._save_thread is not None
            assert store._save_thread.isRunning()
        finally:
            release.set()
            store._stop_save_threads()


@pytest.mark.parametrize("background", [False, True])
def test_destroying_store_during_write_keeps_snapshot(
    qtbot, tmp_path, monkeypatch, background,
):
    """宿主关闭后写完已受理的手动或自动保存，不回调已经销毁的界面。"""
    project = Project()
    project.add_sentence(Sentence.from_text("保存内容", project.get_default_singer().id))
    store = ProjectStore()
    store.load_project(project)
    path = str(tmp_path / "pending.sug")
    started, release = threading.Event(), threading.Event()
    write = SugProjectParser.write
    completed = []
    baseline = task_runner.running_tasks()

    def delayed(*args, **kwargs):
        started.set()
        assert release.wait(5)
        return write(*args, **kwargs)

    monkeypatch.setattr(SugProjectParser, "write", staticmethod(delayed))
    store.save_finished.connect(completed.append)
    try:
        if background:
            assert store._launch_save(
                path, on_finished=completed.append, on_error=completed.append, is_background=True,
            )
        else:
            assert store.save(path)
        qtbot.waitUntil(started.is_set)
        sip.delete(store)
    finally:
        release.set()
        qtbot.waitUntil(lambda: task_runner.running_tasks() <= baseline)
    saved, _ = SugProjectParser.load_with_extras(path)
    assert saved.sentences[0].text == "保存内容"
    assert not completed


def test_script_exit_waits_for_accepted_save(tmp_path):
    """脚本宿主不调用 app.exec() 时，退出也要写完已受理的项目。"""
    import subprocess
    import sys
    import textwrap
    from pathlib import Path

    path = tmp_path / "pending.sug"
    script = textwrap.dedent("""
        import atexit
        import sys
        import threading
        from PyQt6.QtCore import QCoreApplication
        from strange_uta_game.backend.domain import Project, Sentence
        from strange_uta_game.frontend.project_store import ProjectStore, ProjectSaveWorker

        app = QCoreApplication([])
        store = ProjectStore()
        project = Project()
        project.add_sentence(Sentence.from_text("pending", project.get_default_singer().id))
        store.load_project(project)
        started, release = threading.Event(), threading.Event()
        run = ProjectSaveWorker.run

        def gated(self):
            started.set()
            if release.wait(5):
                run(self)

        ProjectSaveWorker.run = gated
        assert store.save(sys.argv[1])
        assert started.wait(5)
        # atexit 后注册的函数先执行，让写入只在解释器退出时才开始。
        atexit.register(release.set)
    """)
    subprocess.run(
        [sys.executable, "-c", script, str(path)],
        cwd=tmp_path,
        env={
            **os.environ,
            "PYTHONPATH": str(Path(project_store_module.__file__).resolve().parents[2]),
            "QT_QPA_PLATFORM": "offscreen",
            "SUG_CONFIG_DIR": str(tmp_path / "config"),
        },
        timeout=20,
        check=True,
    )
    saved, _ = SugProjectParser.load_with_extras(str(path))
    assert saved.sentences[0].text == "pending"


def test_save_completion_after_close_does_not_restore_path(qtbot, tmp_path):
    """关闭前受理的保存仍然通知成功，但不能恢复已关闭项目的路径。"""
    store = ProjectStore()
    store.load_project(Project())
    target = str(tmp_path / "closed.sug")
    saved = []
    store.save_finished.connect(saved.append)
    assert store.save(target)
    store.close_project()
    qtbot.waitUntil(lambda: saved == [target])
    assert store.project is None
    assert store.save_path is None
    store.deleteLater()


def test_previous_save_cleanup_cannot_clear_next_save_slot(qapp, qtbot, tmp_path, monkeypatch):
    """旧线程已停止但完成信号尚在队列中时，新项目可以安全开始保存。"""
    store = ProjectStore()
    store.load_project(Project())
    assert store.save(str(tmp_path / "first.sug"))
    store.load_project(Project())

    started, release = threading.Event(), threading.Event()
    write = SugProjectParser.write

    def delayed(*args, **kwargs):
        started.set()
        assert release.wait(5)
        return write(*args, **kwargs)

    monkeypatch.setattr(SugProjectParser, "write", staticmethod(delayed))
    target = str(tmp_path / "second.sug")
    try:
        assert store.save(target)
        qtbot.waitUntil(started.is_set)
        # 处理旧项目排队中的 finished 和清理回调。
        qapp.processEvents()
        assert store._save_thread is not None and store._save_thread.isRunning()
        assert not store.save(target)
    finally:
        release.set()
        qtbot.waitUntil(lambda: store._save_thread is None)
    assert store.save_path == target
    store.deleteLater()


class TestManualSaveEpoch:
    def test_keeps_dirty_when_edit_during_save_window(self):
        """保存窗口期的新编辑不得被完成回调清掉 dirty（C1）。"""
        store = _make_store()
        store._dirty = True
        epoch_at_save = store._edit_epoch
        store.notify("lyrics")  # 保存窗口期（写盘进行中）的新编辑
        assert store._edit_epoch == epoch_at_save + 1

        store._on_manual_save_finished("song.sug", 0, epoch_at_save)
        assert store._dirty is True

    def test_clears_dirty_when_no_edit_during_window(self):
        store = _make_store()
        store._dirty = True
        store._on_manual_save_finished("song.sug", 0, store._edit_epoch)
        assert store._dirty is False

    def test_mark_dirty_bumps_epoch(self):
        store = _make_store()
        before = store._edit_epoch
        store.mark_dirty()
        assert store._edit_epoch == before + 1
        assert store._dirty is True

    def test_notify_bumps_epoch(self):
        store = _make_store()
        before = store._edit_epoch
        store.notify("timetags")
        assert store._edit_epoch == before + 1

    def test_set_original_media_path_bumps_epoch(self):
        store = _make_store()
        before = store._edit_epoch
        store.set_original_media_path("x.mp3")
        assert store._edit_epoch == before + 1


class TestLoadProjectStopsThreads:
    def test_load_stops_threads_before_cleanup(self, tmp_path, monkeypatch):
        order: list[str] = []
        store = _make_store()
        monkeypatch.setattr(store, "_stop_save_threads", lambda: order.append("stop"))
        monkeypatch.setattr(store, "cleanup_temp_files", lambda: order.append("cleanup"))
        store.load_project(object(), save_path=str(tmp_path / "p.sug"))
        # 必须先停在途保存线程，否则其回调把旧项目写回刚删掉的 .temp（C10）
        assert order == ["stop", "cleanup"]

    def test_close_stops_threads_before_cleanup(self, monkeypatch):
        order: list[str] = []
        store = _make_store()
        monkeypatch.setattr(store, "_stop_save_threads", lambda: order.append("stop"))
        monkeypatch.setattr(store, "cleanup_temp_files", lambda: order.append("cleanup"))
        store.close_project()
        assert order == ["stop", "cleanup"]


class TestWaitForManualSave:
    def test_noop_without_thread(self):
        store = ProjectStore()
        store.wait_for_manual_save(1000)  # 不抛、不卡

    def test_waits_for_running_thread(self):
        store = ProjectStore()
        thread = QThread()
        thread.start()
        store._save_thread = thread
        try:
            store.wait_for_manual_save(5000)
            assert not thread.isRunning()
        finally:
            thread.wait(1000)


class TestCrashRecoveryOrdering:
    def test_picks_newest_candidate(self, tmp_path, monkeypatch):
        old = tmp_path / ".old.sug.temp"
        new = tmp_path / ".new.sug.temp"
        old.write_bytes(b"x")
        new.write_bytes(b"x")
        os.utime(old, (1000000, 1000000))
        os.utime(new, (2000000, 2000000))
        monkeypatch.setattr(
            ProjectStore, "_crash_recovery_dirs", staticmethod(lambda: [tmp_path])
        )
        monkeypatch.setattr(
            project_store_module.SugProjectParser,
            "load_with_extras",
            lambda path: ("proj", {}),
        )
        result = ProjectStore.load_crash_recovery()
        assert result is not None
        # 多项目并存时恢复最近编辑的，而不是 glob 顺序第一个（I11）
        assert result[1] == str(new)

    def test_untitled_still_has_priority(self, tmp_path, monkeypatch):
        untitled = tmp_path / ".untitled.sug.temp"
        untitled.write_bytes(b"x")
        newer = tmp_path / ".newer.sug.temp"
        newer.write_bytes(b"x")
        os.utime(newer, (2000000, 2000000))
        monkeypatch.setattr(
            ProjectStore, "_crash_recovery_dirs", staticmethod(lambda: [tmp_path])
        )
        monkeypatch.setattr(
            project_store_module.SugProjectParser,
            "load_with_extras",
            lambda path: ("proj", {}),
        )
        result = ProjectStore.load_crash_recovery()
        assert result is not None
        assert result[1] == str(untitled)


class TestLegacyTempDirs:
    def test_crash_recovery_dirs_include_legacy(self, tmp_path, monkeypatch):
        from strange_uta_game.frontend.settings.app_settings import AppSettings

        legacy = tmp_path / "legacy" / "ProjectBackup" / ".temp"
        legacy.mkdir(parents=True)
        monkeypatch.setattr(project_store_module, "_temp_dir", lambda: tmp_path / "cur")
        monkeypatch.setattr(project_store_module, "_cache_dir", lambda: tmp_path / "cache")
        monkeypatch.setattr(
            project_store_module.app_dirs, "default_backup_dir",
            lambda: tmp_path / "backup",
        )
        s = AppSettings()
        old = s.get("auto_save.legacy_temp_dirs", [])
        # 一个真实存在、一个不存在：缺失路径应被过滤
        s.set("auto_save.legacy_temp_dirs", [str(legacy), str(tmp_path / "gone")])
        try:
            dirs = ProjectStore._crash_recovery_dirs()
        finally:
            s.set("auto_save.legacy_temp_dirs", old if isinstance(old, list) else [])
        assert legacy in dirs
        assert tmp_path / "gone" not in dirs
        # 常规三处扫描位置仍保留
        assert tmp_path / "cur" in dirs
        assert tmp_path / "backup" / ".temp" in dirs
