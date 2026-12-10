"""ProjectStore 宿主目录（嵌入模式的作品文件夹）优先级测试。

宿主目录只是叠加在原有优先级链最前面的一层：
- working_dir：已保存项目 > 宿主打开目录 > 音频 > 歌词 > last_export_dir
- save_dir：宿主保存目录 > SUG 默认保存目录 > working_dir
- export_dir：宿主导出目录 > 默认导出目录 > working_dir
宿主不提供、目录不存在或提供者抛异常时，行为与未注册时完全一致。
"""

from __future__ import annotations

from strange_uta_game.frontend.project_store import (
    HOST_DIR_EXPORT,
    HOST_DIR_OPEN,
    HOST_DIR_SAVE,
    ProjectStore,
)


def _patch_settings(monkeypatch, **values):
    keys = {
        "export.default_export_dir": values.get("default_export_dir", ""),
        "auto_save.default_save_dir": values.get("default_save_dir", ""),
        "export.last_export_dir": values.get("last_export_dir", ""),
    }

    class _FakeSettings:
        def get(self, key, default=None):
            return keys.get(key, default)

    monkeypatch.setattr(
        "strange_uta_game.frontend.settings.app_settings.AppSettings",
        _FakeSettings,
    )


def _dirs(tmp_path, *names):
    result = []
    for name in names:
        path = tmp_path / name
        path.mkdir()
        result.append(path)
    return result


def test_without_provider_chain_is_unchanged(qapp, monkeypatch, tmp_path):
    audio, default_export, default_save = _dirs(tmp_path, "audio", "dexp", "dsave")
    _patch_settings(monkeypatch, default_export_dir=str(default_export), default_save_dir=str(default_save))
    store = ProjectStore()
    store._audio_path = str(audio / "song.wav")

    assert store.working_dir == str(audio)
    assert store.export_dir == str(default_export)
    assert store.save_dir == str(default_save)


def test_host_dirs_come_first_except_saved_project(qapp, monkeypatch, tmp_path):
    audio, default_export, default_save, folder, project = _dirs(
        tmp_path, "audio", "dexp", "dsave", "folder", "project"
    )
    _patch_settings(monkeypatch, default_export_dir=str(default_export), default_save_dir=str(default_save))
    store = ProjectStore()
    store._audio_path = str(audio / "song.wav")
    purposes: list[str] = []

    def provider(purpose):
        purposes.append(purpose)
        return str(folder)

    store.set_host_dir_provider(provider)
    assert store.working_dir == str(folder)
    assert store.export_dir == str(folder)
    assert store.save_dir == str(folder)
    assert {HOST_DIR_OPEN, HOST_DIR_SAVE, HOST_DIR_EXPORT} <= set(purposes)

    # 已正式保存的项目从它自己的位置打开
    store._project = object()
    store._save_path = str(project / "song.sug")
    assert store.working_dir == str(project)
    assert store.export_dir == str(folder)


def test_provider_can_decline_a_purpose(qapp, monkeypatch, tmp_path):
    audio, folder, default_export = _dirs(tmp_path, "audio", "folder", "dexp")
    _patch_settings(monkeypatch, default_export_dir=str(default_export))
    store = ProjectStore()
    store._audio_path = str(audio / "song.wav")
    store.set_host_dir_provider(lambda purpose: str(folder) if purpose == HOST_DIR_OPEN else None)

    assert store.working_dir == str(folder)
    assert store.export_dir == str(default_export)
    assert store.save_dir == str(folder)  # 无默认保存目录时回退到 working_dir


def test_missing_dir_or_failing_provider_falls_back(qapp, monkeypatch, tmp_path):
    (audio,) = _dirs(tmp_path, "audio")
    _patch_settings(monkeypatch)
    store = ProjectStore()
    store._audio_path = str(audio / "song.wav")

    store.set_host_dir_provider(lambda _purpose: str(tmp_path / "gone"))
    assert store.working_dir == str(audio)

    def broken(_purpose):
        raise RuntimeError("boom")

    store.set_host_dir_provider(broken)
    assert store.working_dir == str(audio)
    assert store.export_dir == str(audio)


def test_suggested_save_path_uses_host_dir(qapp, monkeypatch, tmp_path):
    (folder,) = _dirs(tmp_path, "folder")
    _patch_settings(monkeypatch)
    store = ProjectStore()
    store._audio_path = str(tmp_path / "song.wav")
    store.set_host_dir_provider(lambda _purpose: str(folder))

    assert store.suggested_save_path(".sug") == str(folder / "song.sug")


def test_host_dirs_changed_signal(qapp, monkeypatch, tmp_path):
    _patch_settings(monkeypatch)
    store = ProjectStore()
    seen: list[int] = []
    store.host_dirs_changed.connect(lambda: seen.append(1))

    store.set_host_dir_provider(lambda _purpose: None)
    store.notify_host_dirs_changed()
    store.set_host_dir_provider(None)

    assert len(seen) == 3


def test_export_page_follows_host_dir_changes(qapp, monkeypatch, tmp_path):
    from strange_uta_game.frontend.export.export_interface import ExportInterface

    (folder,) = _dirs(tmp_path, "folder")
    _patch_settings(monkeypatch)
    store = ProjectStore()
    page = ExportInterface()
    page.set_store(store)
    active = {"dir": str(folder)}
    store.set_host_dir_provider(lambda _purpose: active["dir"])
    assert page.line_output.text() == str(folder)

    # 关闭作品文件夹后推不出目录：清空预填，不留旧路径
    active["dir"] = None
    store.notify_host_dirs_changed()
    assert page.line_output.text() == ""

    page.deleteLater()
    qapp.processEvents()
