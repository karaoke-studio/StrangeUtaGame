"""嵌入契约回归测试。

守护 docs/EMBEDDING.md 描述的 SUG↔宿主嵌入契约。改 embedded 代码后跑这个，
确认契约没破、且 standalone 行为没回退。

- 不依赖宿主（用 MockProvider 模拟 SettingsProvider）。
- 需要 QApplication 的用例用 pytest-qt 的 `qapp` fixture。
"""

from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import pytest

from strange_uta_game.frontend.settings.app_settings import (
    SHORTCUT_DEFAULTS_MAC_REV,
    SHORTCUT_DEFAULTS_REV,
    AppSettings,
    SettingsProvider,
)


class MockProvider:
    """最小 SettingsProvider 实现，所有数据存内存。"""

    def __init__(self):
        self.main = {}
        self.extra = {}

    def load(self):
        return deepcopy(self.main)

    def save(self, d):
        self.main = deepcopy(d)
        self._count("save")

    def _count(self, kind):
        counter = getattr(self, "_write_counter", None)
        if counter is not None:
            counter.append(kind)

    def load_extra(self, key, default):
        return deepcopy(self.extra.get(key, default))

    def save_extra(self, key, data):
        self.extra[key] = deepcopy(data)
        self._count("extra")


class CountingProvider(MockProvider):
    """带写入计数的 MockProvider（save / save_partial / save_extra）。"""

    def __init__(self):
        super().__init__()
        self._write_counter = []
        self.save_calls = 0
        self.partial_calls = 0
        self.extra_writes = 0

    def _count(self, kind):
        self._write_counter.append(kind)
        if kind in ("save", "partial"):
            self.save_calls += 1
        elif kind == "extra":
            self.extra_writes += 1

    def save_partial(self, payload):
        for path, value in payload.items():
            t = self.main
            keys = path.split(".")
            for key in keys[:-1]:
                t = t.setdefault(key, {})
            t[keys[-1]] = deepcopy(value)
        self._count("partial")

    def load_extra(self, key, default):
        return deepcopy(self.extra.get(key, default))

    def save_extra(self, key, data):
        self.extra[key] = deepcopy(data)


@pytest.fixture
def reset_default_provider():
    """确保 set_default_provider 的进程级全局状态不泄漏到其它测试。"""
    yield
    AppSettings.set_default_provider(None)


class TestSettingsProviderContract:
    def test_runtime_checkable(self):
        assert isinstance(MockProvider(), SettingsProvider)

    def test_provider_mode_skips_filesystem(self):
        s = AppSettings(provider=MockProvider())
        assert s._config_path is None
        assert s._dict_path is None
        assert s._singers_path is None
        # 内嵌默认值仍可读
        assert s.get("audio.default_volume") == 80

    def test_legacy_flat_shortcuts_migrated_on_provider_load(self):
        """宿主存储里的旧扁平键位在加载时自动转化进双模式并写回宿主。

        深度合并后打包默认的 shortcuts.{mode}.* 恒存在，读取优先级会遮蔽
        旧扁平键——不迁移的话老嵌入用户的自定义键位静默回落打包默认
        （standalone 同款转化在 timing_interface._collect_shortcut_map，
        其「模式键缺失」条件在嵌入模式永不成立，故须在 provider 加载
        路径做）。
        """
        p = CountingProvider()
        p.main = {"shortcuts": {"remove_checkpoint": "9:short"}}
        s = AppSettings(provider=p)

        # 内存读值：两个模式都吃到用户的旧扁平键位（而非打包默认）
        assert s.get("shortcuts.timing_mode.remove_checkpoint") == "9:short"
        assert s.get("shortcuts.edit_mode.remove_checkpoint") == "9:short"
        # 已持久化回宿主
        assert p.main["shortcuts"]["timing_mode"]["remove_checkpoint"] == "9:short"
        assert p.main["shortcuts"]["edit_mode"]["remove_checkpoint"] == "9:short"
        # 旧扁平键保留（惰性残留：save_partial 无法表达删除）
        assert p.main["shortcuts"]["remove_checkpoint"] == "9:short"

    def test_explicit_mode_key_not_overwritten_by_flat(self):
        """宿主已显式存储的模式键不被旧扁平值覆盖（用户后来改的值优先）。"""
        p = CountingProvider()
        p.main = {
            "shortcuts": {
                "remove_checkpoint": "9:short",
                "edit_mode": {"remove_checkpoint": "8:short"},
            }
        }
        s = AppSettings(provider=p)

        assert s.get("shortcuts.edit_mode.remove_checkpoint") == "8:short"
        # 未显式存储的模式仍从扁平键转化
        assert s.get("shortcuts.timing_mode.remove_checkpoint") == "9:short"

    def test_no_flat_keys_no_write_on_load(self):
        """宿主无旧扁平键位：加载不触发任何写（构造即写会打扰宿主）。

        首次构造的词典引导写入（applied_dictionary_version 等）是既有
        行为，先构造一次完成引导、清零计数后再验证键位迁移不产生写入。
        """
        p = CountingProvider()
        AppSettings(provider=p)  # 词典引导
        assert p.save_calls > 0  # 引导写入(既有行为)
        p.save_calls = 0

        p.main = {
            "audio": {"default_volume": 42},
            "applied_dictionary_version": 999,
            # 已经完成快捷键默认值迁移（否则首次加载会写一次性标记）
            "shortcut_defaults_rev": SHORTCUT_DEFAULTS_REV,
            "shortcut_defaults_mac_rev": SHORTCUT_DEFAULTS_MAC_REV,
        }
        s = AppSettings(provider=p)
        s.reload()
        assert p.save_calls == 0, "无迁移不应写宿主存储"

    def test_flat_migration_idempotent(self):
        """迁移幂等：转化写回后再次构造/重载不再产生新写入。"""
        p = CountingProvider()
        p.main = {"shortcuts": {"remove_checkpoint": "9:short"}}
        AppSettings(provider=p)
        first_writes = p.save_calls
        assert first_writes > 0

        AppSettings(provider=p)  # 共享实例缓存命中,不重跑——用显式 reload 验证
        s = AppSettings(provider=p)
        s.reload()
        assert p.save_calls == first_writes, "第二次加载不应再写宿主"

    def test_main_config_roundtrip(self):
        p = MockProvider()
        s = AppSettings(provider=p)
        s.set("audio.default_volume", 42)
        s.save()
        assert p.main["audio"]["default_volume"] == 42
        # reload 丢弃内存改动、回到 provider 值
        s.set("audio.default_volume", 999)
        s.reload()
        assert s.get("audio.default_volume") == 42

    def test_dictionary_via_provider(self):
        p = MockProvider()
        s = AppSettings(provider=p)
        s.register_dictionary_word("漢字", "かんじ")
        assert any(e.get("word") == "漢字" for e in s.load_dictionary())
        assert any(e.get("word") == "漢字" for e in p.extra.get("dictionary", []))

    def test_empty_provider_receives_packaged_dictionary_and_version(self):
        p = MockProvider()
        s = AppSettings(provider=p)

        assert s.load_dictionary()
        assert p.extra["dictionary"] == s.load_dictionary()
        assert p.main["applied_dictionary_version"] == s.get("dictionary_version")

    def test_current_version_preserves_intentionally_empty_dictionary(self):
        p = MockProvider()
        packaged_version = AppSettings(provider=p).get("dictionary_version")
        p.main = {"applied_dictionary_version": packaged_version}
        p.extra["dictionary"] = []

        s = AppSettings(provider=p)

        assert s.load_dictionary() == []

    def test_provider_upgrade_keeps_custom_entries(self):
        p = MockProvider()
        p.main = {"applied_dictionary_version": 0}
        p.extra["dictionary"] = [
            {"enabled": True, "word": "custom-only", "reading": "custom"}
        ]

        s = AppSettings(provider=p)

        assert any(e.get("word") == "custom-only" for e in s.load_dictionary())
        assert len(s.load_dictionary()) > 1
        assert p.main["applied_dictionary_version"] == s.get("dictionary_version")

    def test_singers_via_provider(self):
        p = MockProvider()
        s = AppSettings(provider=p)
        s.save_singer_presets([{"name": "歌手A"}])
        assert any(x.get("name") == "歌手A" for x in s.load_singer_presets())
        assert any(x.get("name") == "歌手A" for x in p.extra.get("singers", []))

    def test_network_dictionary_auto_update_via_provider(self, monkeypatch):
        from strange_uta_game.backend.infrastructure import network_dictionary

        p = MockProvider()
        p.main = {
            "network_dictionary": {
                "enabled": True,
                "auto_update": {
                    "enabled": True,
                    "interval_value": 1,
                    "interval_unit": "week",
                },
                "last_auto_update_at": 0,
                "source_order": ["local", "custom"],
                "sources": [
                    {
                        "id": "custom",
                        "name": "测试源",
                        "url": "https://example.invalid/dictionary.json",
                        "enabled": True,
                    }
                ],
            }
        }

        def fake_update(doc, *, timeout=8.0, proxies=None):
            # proxies：maybe_auto_update_network_dictionary 现在透传应用代理
            source = next(s for s in doc["sources"] if s["id"] == "custom")
            source["entries"] = [{"word": "漢字", "reading": "かんじ"}]
            source["last_fetched"] = 123
            return (["测试源: 1 条"], [])

        monkeypatch.setattr(network_dictionary, "auto_update_enabled_sources", fake_update)

        ok, failed, ran = AppSettings(provider=p).maybe_auto_update_network_dictionary()

        assert (ok, failed, ran) == (["测试源: 1 条"], [], True)
        assert p.extra["network"]["custom"]["entries"] == [
            {"word": "漢字", "reading": "かんじ"}
        ]
        assert p.main["network_dictionary"]["auto_update"]["enabled"] is True
        assert p.main["network_dictionary"]["last_auto_update_at"] > 0

    def test_deepcopy_isolation(self):
        p = MockProvider()
        s = AppSettings(provider=p)
        s.register_dictionary_word("foo", "bar")
        got = s.load_dictionary()
        got.append({"word": "POISON", "reading": "x"})
        assert not any(e.get("word") == "POISON" for e in s.load_dictionary())

    def test_set_default_provider(self, reset_default_provider):
        p = MockProvider()
        AppSettings.set_default_provider(p)
        bare = AppSettings()  # 裸调用应自动走全局 provider
        assert bare._provider is p

    def test_explicit_provider_beats_default(self, reset_default_provider):
        default_p = MockProvider()
        explicit_p = MockProvider()
        AppSettings.set_default_provider(default_p)
        s = AppSettings(provider=explicit_p)
        assert s._provider is explicit_p


class TestCacheRedirectContract:
    def test_env_redirects_all_three(self, tmp_path, monkeypatch):
        monkeypatch.setenv("SUG_CACHE_DIR", str(tmp_path))
        from strange_uta_game.frontend import project_store as ps
        from strange_uta_game.backend.infrastructure.audio import tsm_cache, video_converter

        assert ps._get_cache_dir() == tmp_path
        assert tsm_cache._get_cache_dir() == tmp_path
        # video_converter 的提取音频固定在 .cache 的 extracted 子目录下
        assert video_converter._get_cache_dir() == tmp_path / "extracted"

    def test_untitled_temp_is_lazy(self, tmp_path, monkeypatch):
        # 项目临时文件已迁移到备份目录下的隐藏 .temp 子目录（SUG_BACKUP_DIR 可重定向）。
        monkeypatch.setenv("SUG_BACKUP_DIR", str(tmp_path))
        from strange_uta_game.frontend import project_store as ps

        temp_parent = ps._untitled_temp_path().parent
        assert temp_parent == ps._temp_dir()
        assert temp_parent == tmp_path / ".temp"

    def test_no_env_is_standalone(self, monkeypatch):
        import sys

        monkeypatch.delenv("SUG_CACHE_DIR", raising=False)
        from strange_uta_game.frontend import project_store as ps

        cache = ps._get_cache_dir()
        if sys.platform == "darwin":
            # macOS：bundle 只读，缓存落在 ~/Library/Caches/<App>
            assert "Caches" in cache.parts
        else:
            assert cache.name == ".cache"


@pytest.mark.parametrize("host_destroys_first", [False, True])
def test_embedded_exit_cleanup_only_disposes_the_editor(qapp, monkeypatch, host_destroys_first):
    """脚本宿主直接结束 Python 时也能释放编辑器，无需关闭整个应用。"""
    import atexit

    from PyQt6 import sip
    from PyQt6.QtWidgets import QWidget

    from strange_uta_game.frontend.main_window import _bind_embedded_lifetime

    parent = QWidget()
    editor = QWidget(parent)
    hooks = []
    monkeypatch.setattr(atexit, "register", hooks.append)
    monkeypatch.setattr(atexit, "unregister", hooks.remove)
    _bind_embedded_lifetime(editor)
    [dispose] = hooks
    if host_destroys_first:
        sip.delete(editor)
        assert not hooks
    dispose()
    assert sip.isdeleted(editor) and not sip.isdeleted(parent)
    assert not sip.isdeleted(qapp)
    assert not hooks
    parent.deleteLater()


class TestEmbeddedUIContract:
    """about 页在 embedded 隐藏 standalone-only 入口，standalone 正常显示。"""

    def _make_about(self, qapp):
        from strange_uta_game.frontend.settings.sub_interfaces.about import (
            AboutSubInterface,
        )

        return AboutSubInterface()

    def test_hidden_in_embedded(self, qapp):
        about = self._make_about(qapp)
        embedded_settings = SimpleNamespace(
            _provider=object(),
            _config_path=None,
            config_paths=SimpleNamespace(config=None),
            get=lambda k, d=None: d,
        )
        about.load_settings(embedded_settings)
        assert about._path_card.isHidden()
        assert about.tools_group.isHidden()
        # 语言归宿主独占（与主题同理，见 EMBEDDING.md §5）
        assert about.language_group.isHidden()

    def test_visible_in_standalone(self, qapp):
        about = self._make_about(qapp)
        standalone_settings = SimpleNamespace(
            _provider=None,
            _config_path=Path("C:/x/config.json"),
            config_paths=SimpleNamespace(config=Path("C:/x/config.json")),
            get=lambda k, d=None: d,
        )
        about.load_settings(standalone_settings)
        assert not about._path_card.isHidden()
        assert not about.tools_group.isHidden()
        # standalone 红线：语言卡必须可见
        assert not about.language_group.isHidden()

    def test_language_change_noop_in_embedded(self, qapp):
        """即使 embedded 下程序化触发了语言变更信号，SUG 也不应改 ui.language
        或调 localization.apply_language —— 否则会污染宿主语言态。"""
        from strange_uta_game.frontend.localization import localization

        about = self._make_about(qapp)
        captured = {"set": [], "save": 0}
        embedded_settings = SimpleNamespace(
            _provider=object(),
            _config_path=None,
            get=lambda k, d=None: d,
            set=lambda k, v: captured["set"].append((k, v)),
            save=lambda: captured.update(save=captured["save"] + 1),
        )
        about.load_settings(embedded_settings)
        before_code = localization.current_code

        # 直接调内部 handler 模拟"宿主或代码以某种方式触发了 index_changed"
        about._on_language_changed(0)

        assert captured["set"] == [], "embedded 下不得写 ui.language"
        assert captured["save"] == 0, "embedded 下不得 save"
        assert localization.current_code == before_code, (
            "embedded 下 SUG 不得改全局 LocalizationManager"
        )

    def test_dead_buttons_no_crash_in_embedded(self, qapp):
        about = self._make_about(qapp)
        about.load_settings(
            SimpleNamespace(
                _provider=object(),
                _config_path=None,
                config_paths=SimpleNamespace(config=None),
                get=lambda k, d=None: d,
            )
        )
        # config_paths.config is None -> 必须早返回，不能 None.parent 崩
        about._open_config_dir()
        about._change_config_dir()

    def test_export_to_next_button_only_exists_in_embedded(self, qapp):
        from strange_uta_game.frontend.export.export_interface import ExportInterface

        standalone = ExportInterface(embedded=False)
        embedded = ExportInterface(embedded=True)

        assert standalone.btn_export_to_next is None
        assert standalone._export_button_row.count() == 1
        assert embedded.btn_export_to_next is not None
        assert embedded.btn_export_to_next.text() == "进入下一步"
        assert embedded._export_button_row.count() == 2
        assert embedded._export_button_row.stretch(0) == 1
        assert embedded._export_button_row.stretch(1) == 1

    def test_export_to_next_button_emits_public_signal(self, qapp):
        from strange_uta_game.frontend.export.export_interface import ExportInterface
        from strange_uta_game.backend.domain import Project

        page = ExportInterface(embedded=True)
        # 「进入下一步」先过 _on_export_to_next：无过滤器时直接发信号。
        # 无项目会被拦截（提示「无项目」），先挂一个最小项目。
        page.set_project(Project())
        emitted = []
        page.export_to_next_requested.connect(lambda: emitted.append(True))

        page.btn_export_to_next.click()

        assert emitted == [True]

    def test_export_to_next_payload_is_isolated_and_complete(self):
        from strange_uta_game.frontend.main_window import MainWindow

        tags = {"title": "标签曲名", "custom": ["@Emoji=主唱"]}
        project = SimpleNamespace(
            metadata=SimpleNamespace(title="曲名"), singers=[], nicokara_tags=tags,
        )
        store = SimpleNamespace(
            project=project,
            save_path="D:/songs/song.sug",
            original_media_path="D:/songs/song.webm",
            audio_path="D:/cache/song.mp3",
            get_saveable_media_path=lambda: "D:/songs/song.webm",
        )
        host = SimpleNamespace(_store=store)

        payload = MainWindow.export_to_next_payload(host)

        assert payload["project"] is not project
        assert payload["nicokara_tags"] == tags
        assert payload["nicokara_tags"] is not tags
        assert payload["nicokara_tags"]["custom"] is not tags["custom"]
        assert payload["source_path"] == "D:/songs/song.sug"
        assert payload["media_path"] == "D:/songs/song.webm"
        assert payload["media_kind"] == "video"
        assert payload["audio_path"] == "D:/cache/song.mp3"
        # 无 axis_groups（旧式 project 对象）→ 单轴
        assert payload["axis_plan"] == {
            "mode": "single",
            "groups": [],
            "unassigned": [],
        }

    def test_export_to_next_payload_axis_plan_split_mode(self):
        """axis_groups 非空 → mode=split，组结构 / 演唱者快照 / 未入组齐全。"""
        from strange_uta_game.frontend.main_window import MainWindow
        from strange_uta_game.backend.domain import AxisGroup

        project = SimpleNamespace(
            metadata=SimpleNamespace(title="曲名"),
            nicokara_tags={},
            singers=[
                SimpleNamespace(id="a", name="A", color="#FF0000",
                                color_mode="solid", split_colors=[], enabled=True),
                SimpleNamespace(id="b", name="B", color="#00FF00",
                                color_mode="split", split_colors=["#0000FF"],
                                enabled=True),
                SimpleNamespace(id="c", name="C", color="#0000FF",
                                color_mode="solid", split_colors=[], enabled=False),
            ],
            axis_groups=[
                AxisGroup(name="轴1", singer_ids=["a", "b"]),
                AxisGroup(name="轴2", singer_ids=["b", "ghost"]),  # ghost 引用被过滤
            ],
        )
        store = SimpleNamespace(
            project=project,
            save_path="D:/songs/song.sug",
            original_media_path=None,
            audio_path=None,
            get_saveable_media_path=lambda: None,
        )
        host = SimpleNamespace(
            _store=store,
            settingInterface=SimpleNamespace(
                get_settings=lambda: SimpleNamespace(get=lambda key: None)
            ),
        )

        payload = MainWindow.export_to_next_payload(host)
        plan = payload["axis_plan"]

        assert plan["mode"] == "split"
        assert [g["name"] for g in plan["groups"]] == ["轴1", "轴2"]
        assert plan["groups"][0]["singer_ids"] == ["a", "b"]
        assert plan["groups"][1]["singer_ids"] == ["b"]
        # 主分组归一化：源数据未标记 → 首组为主分组，且只有一个
        assert [g["is_primary"] for g in plan["groups"]] == [True, False]
        # 组内冗余演唱者快照（宿主免反查 project）
        assert plan["groups"][0]["singers"] == [
            {"id": "a", "name": "A", "color": "#FF0000",
             "color_mode": "solid", "split_colors": []},
            {"id": "b", "name": "B", "color": "#00FF00",
             "color_mode": "split", "split_colors": ["#0000FF"]},
        ]
        # 未入组：只有启用的演唱者（禁用的 c 不参与分轴）
        assert plan["unassigned"] == []

        # 未入组示例：把 a 移出所有组
        project.axis_groups = [AxisGroup(name="轴2", singer_ids=["b"])]
        plan2 = MainWindow.export_to_next_payload(host)["axis_plan"]
        assert plan2["unassigned"] == ["a"]

        # 空 = 全部：物化为全部启用歌手（禁用的 c 不含），unassigned 归零
        project.axis_groups = [AxisGroup(name="全轴", singer_ids=[])]
        plan3 = MainWindow.export_to_next_payload(host)["axis_plan"]
        assert plan3["groups"][0]["singer_ids"] == ["a", "b"]
        assert plan3["unassigned"] == []

        # 快照隔离：改 payload 不影响 project
        plan["groups"][0]["singer_ids"].append("POISON")
        assert "POISON" not in project.axis_groups[0].singer_ids

    def test_trigger_save_reports_whether_async_save_started(self):
        from strange_uta_game.frontend.main_window import MainWindow

        started = SimpleNamespace(_on_global_save=lambda: True)
        cancelled = SimpleNamespace(_on_global_save=lambda: False)

        assert MainWindow.trigger_save(started) is True
        assert MainWindow.trigger_save(cancelled) is False

    def test_public_save_lifecycle_signals_exist(self):
        from strange_uta_game.frontend.main_window import MainWindow

        assert MainWindow.project_save_finished is not None
        assert MainWindow.project_save_failed is not None

    def test_public_host_visibility_lifecycle_exists(self):
        from strange_uta_game.frontend.main_window import MainWindow

        assert callable(MainWindow.on_host_visibility_changed)

    def test_host_visibility_forwarded_to_throttle(self, qapp):
        """on_host_visibility_changed 必须转发给前后台节流器。

        嵌入式下宿主隐藏 SUG 区域时宿主顶层窗口仍可见，编辑器自动判定
        看不到这层——只有这条显式通知能让非音频服务降频（EMBEDDING.md §2）。
        """
        from strange_uta_game.frontend import background_throttle as bt
        from strange_uta_game.frontend.main_window import MainWindow

        throttle = bt.background_throttle()
        assert throttle is not None
        # editorInterface 未就绪（SimpleNamespace）也应先完成转发再早返回
        try:
            MainWindow.on_host_visibility_changed(SimpleNamespace(), False)
            assert throttle.is_visible is False

            MainWindow.on_host_visibility_changed(SimpleNamespace(), False)
            assert throttle.is_visible is False  # 幂等

            MainWindow.on_host_visibility_changed(SimpleNamespace(), True)
            # True 恢复自动判定；无可见窗口时为 False，但不再是强制隐藏
            assert throttle._host_hidden is False
        finally:
            bt.set_visibility_override(None)

    def test_network_auto_update_scheduler_uses_default_provider(
        self, monkeypatch, reset_default_provider
    ):
        import threading

        from strange_uta_game.frontend.main_window import MainWindow

        p = MockProvider()
        AppSettings.set_default_provider(p)
        seen_providers = []

        monkeypatch.setattr(
            AppSettings,
            "maybe_auto_update_network_dictionary",
            lambda settings: seen_providers.append(settings._provider),
        )

        class ImmediateThread:
            def __init__(self, *, target, **_kwargs):
                self._target = target

            def start(self):
                self._target()

        monkeypatch.setattr(threading, "Thread", ImmediateThread)

        MainWindow._schedule_network_dict_auto_update(SimpleNamespace())

        assert seen_providers == [p]


class TestExportToNextAxisFlow:
    """「进入下一步」× 导出字幕分组 → 信号链路。

    分组编辑统一在导出页「导出字幕分组」小窗完成；进入下一步只发信号，
    不再弹窗、不改写分组。
    """

    @staticmethod
    def _make_page(qapp):
        from strange_uta_game.frontend.export.export_interface import ExportInterface
        from strange_uta_game.backend.domain import Project, Singer, Sentence

        project = Project(
            singers=[
                Singer(name="A", color="#FF0000", is_default=True),
                Singer(name="B", color="#00FF00"),
            ]
        )
        a, b = project.singers[0].id, project.singers[1].id
        project.add_sentence(Sentence.from_text("あいう", a))
        project.add_sentence(Sentence.from_text("えお", b))

        page = ExportInterface(embedded=True)
        page.set_project(project)
        page._refresh_axis_group_summary()
        dirty_calls = []
        page._store = SimpleNamespace(mark_dirty=lambda: dirty_calls.append(1))
        return page, project, (a, b), dirty_calls

    def test_export_to_next_emits_and_keeps_groups(self, qapp):
        from strange_uta_game.backend.domain import AxisGroup

        page, project, (a, _b), dirty = self._make_page(qapp)
        project.set_axis_groups([AxisGroup(name="轴1", singer_ids=[a])])
        emitted = []
        page.export_to_next_requested.connect(lambda: emitted.append(True))

        page._on_export_to_next()

        assert emitted == [True]
        # 进入下一步不改写分组（编辑归「修改分组...」小窗管）
        assert [(g.name, g.singer_ids) for g in project.axis_groups] == [
            ("轴1", [a])
        ]
        assert not dirty

    def test_export_to_next_never_opens_dialog(self, qapp, monkeypatch):
        """进入下一步不再自动弹出轴分组对话框（原过滤器触发逻辑已移除）。"""
        from strange_uta_game.frontend.export import axis_group_dialog as dlg_mod

        def _boom(*args, **kwargs):
            raise AssertionError("进入下一步不应构造轴分组对话框")

        monkeypatch.setattr(dlg_mod, "AxisGroupDialog", _boom)
        page, _project, _ids, _dirty = self._make_page(qapp)
        emitted = []
        page.export_to_next_requested.connect(lambda: emitted.append(True))

        page._on_export_to_next()

        assert emitted == [True]

    def test_edit_button_dialog_initial_and_write_back(self, qapp, monkeypatch):
        """「修改分组...」：已有分组作为初始态传入对话框，确认后写回。"""
        from strange_uta_game.backend.domain import AxisGroup
        from strange_uta_game.frontend.export import axis_group_dialog as dlg_mod

        page, project, (a, b), dirty = self._make_page(qapp)
        saved = [AxisGroup(name="轴1", singer_ids=[a])]
        project.set_axis_groups(saved)
        page._refresh_axis_group_summary()

        captured = {}

        class FakeDialog:
            def __init__(self, singers, initial_groups=None, parent=None):
                captured["singers"] = singers
                captured["initial"] = initial_groups

            def exec(self):
                return 1  # Accepted

            @staticmethod
            def get_axis_groups():
                return [
                    AxisGroup(name="轴1", singer_ids=[a]),
                    AxisGroup(name="轴2", singer_ids=[a, b]),
                ]

        monkeypatch.setattr(dlg_mod, "AxisGroupDialog", FakeDialog)
        page._on_axis_groups()

        # 已保存分组作为初始态；候选 = 使用中的演唱者
        assert captured["initial"] == saved
        assert captured["singers"] == [(a, "A", "#FF0000"), (b, "B", "#00FF00")]
        assert [(g.name, g.singer_ids) for g in project.axis_groups] == [
            ("轴1", [a]),
            ("轴2", [a, b]),
        ]
        # 写回经 set_axis_groups：主分组归一化（首组）
        assert [g.is_primary for g in project.axis_groups] == [True, False]
        assert dirty
        # 小窗摘要随写回刷新
        assert "轴2" in page._axis_summary_label.text()

    def test_edit_button_cancel_keeps_project(self, qapp, monkeypatch):
        from strange_uta_game.frontend.export import axis_group_dialog as dlg_mod

        page, project, _ids, dirty = self._make_page(qapp)

        class FakeDialog:
            def __init__(self, singers, initial_groups=None, parent=None):
                pass

            def exec(self):
                return 0  # Rejected

        monkeypatch.setattr(dlg_mod, "AxisGroupDialog", FakeDialog)
        page._on_axis_groups()

        assert project.axis_groups == []
        assert not dirty

    def test_summary_reflects_grouping_state(self, qapp):
        from strange_uta_game.backend.domain import AxisGroup

        page, project, (a, b), _dirty = self._make_page(qapp)

        # 未分组
        page._refresh_axis_group_summary()
        assert page._axis_summary_label.text().startswith("未分组")

        # 分组 + 未入组提示
        project.set_axis_groups([AxisGroup(name="轴1", singer_ids=[a])])
        page._refresh_axis_group_summary()
        text = page._axis_summary_label.text()
        assert "共 1 组" in text
        assert "主·轴1（A）" in text
        assert "未入组" in text and "B" in text

        # 空组（= 全部演唱者）：显示「全部」且不再有未入组提示
        project.set_axis_groups([AxisGroup(name="轴1", singer_ids=[])])
        page._refresh_axis_group_summary()
        text = page._axis_summary_label.text()
        assert "轴1（全部）" in text
        assert "未入组" not in text


class TestAxisGroupDialog:
    """轴分组对话框行为（不 exec，直接驱动内部方法）。"""

    SINGERS = [
        ("a", "A", "#FF0000"),
        ("b", "B", "#00FF00"),
        ("c", "C", "#0000FF"),
    ]

    def _make_dialog(self, qapp, initial=None):
        from strange_uta_game.frontend.export.axis_group_dialog import (
            AxisGroupDialog,
        )
        from strange_uta_game.backend.domain import AxisGroup

        groups = None
        if initial is not None:
            groups = []
            for entry in initial:
                name, ids = entry[0], entry[1]
                primary = entry[2] if len(entry) > 2 else False
                groups.append(
                    AxisGroup(name=name, singer_ids=list(ids), is_primary=primary)
                )
        return AxisGroupDialog(list(self.SINGERS), initial_groups=groups)

    def test_initial_groups_restore_cards(self, qapp):
        dialog = self._make_dialog(qapp, initial=[("轴1", {"a", "b"}), ("轴2", {"c"})])
        assert len(dialog._cards) == 2
        assert dialog._cards[0].edit_name.text() == "轴1"
        assert dialog._cards[0].checked_singer_ids() == {"a", "b"}
        assert dialog._cards[1].checked_singer_ids() == {"c"}
        # 只有 1 组时才隐藏删除按钮；2 组时可用
        assert dialog._cards[0].btn_remove.isEnabled()

    def test_single_card_by_default_and_delete_hidden(self, qapp):
        dialog = self._make_dialog(qapp)
        assert len(dialog._cards) == 1
        assert not dialog._cards[0].btn_remove.isEnabled()
        assert not dialog._cards[0].btn_remove.isVisibleTo(dialog)

    def test_add_grows_right_and_remove_keeps_minimum_one(self, qapp):
        dialog = self._make_dialog(qapp)
        first = dialog._cards[0]

        dialog._on_add_group()
        assert len(dialog._cards) == 2
        # 新卡片插在现有卡片右侧（列表末尾 = 最右卡片位），默认名不与现有冲突
        assert dialog._cards[1] is not first
        assert dialog._row_layout.indexOf(dialog._cards[1]) > dialog._row_layout.indexOf(dialog._cards[0])
        assert dialog._cards[1].edit_name.text() == "轴2"

        # 删除后只剩 1 组：删除按钮全部隐藏
        dialog._on_remove_card(dialog._cards[1])
        assert len(dialog._cards) == 1
        assert dialog._cards[0] is first
        assert not first.btn_remove.isEnabled()

        # 再删唯一的组 → no-op
        dialog._on_remove_card(first)
        assert len(dialog._cards) == 1

    def test_get_axis_groups_keeps_empty_as_all_and_orders(self, qapp):
        dialog = self._make_dialog(
            qapp, initial=[("轴1", {"c", "a"}), ("轴2", set())]
        )
        # 空勾选的组保留（singer_ids 为空 = 全部演唱者，不在读取层物化）；
        # 组内顺序按候选列表顺序归一
        groups = dialog.get_axis_groups()
        assert [(g.name, g.singer_ids) for g in groups] == [
            ("轴1", ["a", "c"]),
            ("轴2", []),
        ]

    def test_accept_allows_group_without_singers(self, qapp, monkeypatch):
        """组内不勾选任何演唱者 = 全部演唱者，确认不应被拦截。"""
        from strange_uta_game.frontend.export import axis_group_dialog as dlg_mod

        warned = []
        monkeypatch.setattr(
            dlg_mod, "message_warning",
            lambda *args, **kwargs: warned.append(args),
        )
        dialog = self._make_dialog(qapp, initial=[("轴1", set())])

        dialog._on_accept()

        assert not warned
        assert dialog.result() != 0  # 已 accept

    def test_primary_radio_exclusive_and_default_first(self, qapp):
        dialog = self._make_dialog(
            qapp, initial=[("轴1", {"a"}), ("轴2", {"b"})]
        )
        # 源数据未标记主分组 → 首组默认选中
        assert dialog._cards[0].radio_primary.isChecked()
        assert not dialog._cards[1].radio_primary.isChecked()

        # 切换到轴2 → 轴1 自动取消（跨卡片互斥）
        dialog._cards[1].radio_primary.setChecked(True)
        assert not dialog._cards[0].radio_primary.isChecked()
        assert dialog._cards[1].radio_primary.isChecked()

        groups = dialog.get_axis_groups()
        assert [g.is_primary for g in groups] == [False, True]

    def test_primary_moves_to_first_after_primary_removed(self, qapp):
        dialog = self._make_dialog(
            qapp, initial=[("轴1", {"a"}), ("轴2", {"b"})]
        )
        # 删除主分组（轴1）→ 主分组身份移交剩余首组
        dialog._on_remove_card(dialog._cards[0])
        assert len(dialog._cards) == 1
        assert dialog._cards[0].radio_primary.isChecked()

    def test_accept_blocked_on_empty_group_name(self, qapp, monkeypatch):
        from strange_uta_game.frontend.export import axis_group_dialog as dlg_mod

        warned = []
        monkeypatch.setattr(
            dlg_mod, "message_warning",
            lambda *args, **kwargs: warned.append(args),
        )
        dialog = self._make_dialog(qapp, initial=[("轴1", {"a"})])
        dialog._cards[0].edit_name.setText("   ")

        dialog._on_accept()

        assert any("分组名不能为空" in str(w) for w in warned)
        assert dialog.result() == 0

    def test_accept_blocked_on_duplicate_group_names(self, qapp, monkeypatch):
        from strange_uta_game.frontend.export import axis_group_dialog as dlg_mod

        warned = []
        monkeypatch.setattr(
            dlg_mod, "message_warning",
            lambda *args, **kwargs: warned.append(args),
        )
        dialog = self._make_dialog(
            qapp, initial=[("轴1", {"a"}), ("轴1", {"b"})]
        )

        dialog._on_accept()

        assert any("分组名不能重复" in str(w) for w in warned)
        assert dialog.result() == 0


class TestStandaloneNoRegression:
    def test_file_mode_when_no_provider(self, tmp_path):
        s = AppSettings(config_path=str(tmp_path / "config.json"))
        assert s._provider is None
        assert s._config_path is not None


class TestVideoLoadFfmpegHintContract:
    """视频加载 FFmpeg 缺失提示的指引契约（EMBEDDING §5）。

    embedded 下 SUG 自身的「设置 → 关于/语言 → 工具配置」入口被隐藏
    （about.py tools_group），提示必须引导到工作台设置，否则用户按
    提示找不到任何可操作入口；standalone 下保持原有设置页指引。
    前端 InfoBar（FileLoader）与异步路径透传的 extract_audio
    报错共用 video_converter.is_embedded 判定源与同款文案。
    """

    def _make_video(self, tmp_path):
        video = tmp_path / "v.mp4"
        video.write_bytes(b"x")
        return str(video)

    def test_missing_ffmpeg_points_to_workbench_in_embedded(
        self, tmp_path, monkeypatch, reset_default_provider
    ):
        from strange_uta_game.backend.infrastructure.audio import video_converter

        AppSettings.set_default_provider(MockProvider())
        monkeypatch.setattr(video_converter.shutil, "which", lambda name: None)

        assert video_converter.is_embedded()
        with pytest.raises(RuntimeError) as ei:
            video_converter.extract_audio(self._make_video(tmp_path))
        assert "工作台" in str(ei.value)
        assert "设置 →" not in str(ei.value), "embedded 下不得指向被隐藏的 SUG 设置入口"

    def test_exe_not_found_points_to_workbench_in_embedded(
        self, tmp_path, monkeypatch, reset_default_provider
    ):
        from strange_uta_game.backend.infrastructure.audio import video_converter

        AppSettings.set_default_provider(MockProvider())
        monkeypatch.setattr(video_converter, "is_ffmpeg_available", lambda: True)
        monkeypatch.setattr(video_converter, "get_ffmpeg_path", lambda: "Z:/nonexistent/ffmpeg.exe")

        with pytest.raises(RuntimeError) as ei:
            video_converter.extract_audio(self._make_video(tmp_path))
        assert "工作台" in str(ei.value)

    def test_missing_ffmpeg_keeps_settings_hint_in_standalone(
        self, tmp_path, monkeypatch, reset_default_provider
    ):
        from strange_uta_game.backend.infrastructure.audio import video_converter

        # patch get_ffmpeg_path 隔离宿主机真实 config 的干扰
        monkeypatch.setattr(video_converter, "get_ffmpeg_path", lambda: "ffmpeg")
        monkeypatch.setattr(video_converter.shutil, "which", lambda name: None)

        assert not video_converter.is_embedded()
        with pytest.raises(RuntimeError) as ei:
            video_converter.extract_audio(self._make_video(tmp_path))
        assert "设置 → 关于/语言" in str(ei.value)


def test_embedded_sidebar_slides_vertically_and_settings_tabs_horizontally(
    qtbot, qapp, monkeypatch, reset_default_provider
):
    from unittest.mock import MagicMock

    from PyQt6.QtCore import QPoint, Qt
    from PyQt6.QtTest import QTest
    from PyQt6.QtWidgets import QVBoxLayout, QWidget

    from strange_uta_game.frontend import main_window
    from strange_uta_game.frontend.editor.timing_interface import EditorInterface
    from strange_uta_game.frontend.main_window import MainWindow
    from strange_uta_game.frontend.ui_motion import _TransitionLayer

    audio = MagicMock()
    audio.is_playing.return_value = False
    audio.get_position_ms.return_value = audio.get_duration_ms.return_value = 0
    monkeypatch.setattr(main_window, "install_crash_guard", lambda app: None)
    monkeypatch.setattr(main_window, "install_non_modal_dialog_policy", lambda app: None)
    monkeypatch.setattr(main_window, "set_visibility_override", lambda visible: None)
    monkeypatch.setattr(MainWindow, "_make_audio_engine", lambda self: audio)
    monkeypatch.setattr(MainWindow, "_setup_default_output_device_monitor", lambda self: None)
    monkeypatch.setattr(MainWindow, "_clear_llm_logs", lambda self: None)
    monkeypatch.setattr(MainWindow, "_schedule_network_dict_auto_update", lambda self: None)
    monkeypatch.setattr(EditorInterface, "_init_keysound", lambda self: None)
    host = QWidget()
    qtbot.addWidget(host)
    host.resize(1300, 800)
    window = MainWindow.for_embedding(host, settings_provider=MockProvider())
    QVBoxLayout(host).addWidget(window)
    host.show()
    window.show()
    qapp.processEvents()
    settings = window.settingInterface
    try:
        for page, sign in ((settings, 1), (window.editorInterface, -1)):
            button = window.navigationInterface.widget(page.objectName())
            QTest.mouseClick(button, Qt.MouseButton.LeftButton)
            qapp.processEvents()
            view = window.stackedWidget.view
            layer = view.findChild(
                _TransitionLayer, options=Qt.FindChildOption.FindDirectChildrenOnly
            )
            assert view.currentWidget() is page and page.pos() == QPoint()
            assert layer.isVisible() and layer._slide.x() == 0 and sign * layer._slide.y() > 0
            layer.motion.setCurrentTime(layer.motion.duration())
            if page is settings:
                QTest.mouseClick(settings.pivot.widget("ui"), Qt.MouseButton.LeftButton)
                qapp.processEvents()
                tab = settings.stackedWidget.findChild(_TransitionLayer)
                assert tab.isVisible() and tab._slide.y() == 0 and tab._slide.x() > 0
                tab.motion.setCurrentTime(tab.motion.duration())
    finally:
        window.close()


class TestEmbeddedThemeContract:
    """主题反向写入禁令：embedded 下 SUG 不能改全局 qfluentwidgets Theme，
    也不能掀翻 QApplication palette —— 这两个都归宿主独占。

    根因：``SettingsInterface._apply_theme_setting`` 在改 ``theme.mode`` 时
    会触发 ``_sync_app_palette()`` + ``setTheme()``，是 embedded "半亮半暗"
    崩坏画面的源头。修复后该方法在 embedded 下应 noop。
    """

    def _make_settings_interface(self, qapp, provider):
        from strange_uta_game.frontend.settings.settings_interface import SettingsInterface
        si = SettingsInterface(settings_provider=provider)
        return si

    @pytest.mark.parametrize("bridge", ["explicit", "default", "none"])
    def test_host_theme_change_never_starts_a_second_transition(
        self, qtbot, qapp, monkeypatch, reset_default_provider, bridge
    ):
        from PyQt6.QtTest import QSignalSpy
        from PyQt6.QtWidgets import QVBoxLayout, QWidget

        from strange_uta_game.frontend import appearance, ui_motion
        from strange_uta_game.frontend.settings.settings_interface import (
            SettingsInterface,
        )
        from strange_uta_game.frontend.theme import ThemeMode, theme

        provider = MockProvider()
        if bridge == "default":
            AppSettings.set_default_provider(provider)
        kwargs = {
            "explicit": {"settings_provider": provider},
            "default": {},
            "none": {"embedded": True},
        }[bridge]
        host = QWidget()
        qtbot.addWidget(host)
        host.resize(1100, 740)
        local_applies = []
        monkeypatch.setattr(appearance, "apply_appearance", local_applies.append)
        settings = SettingsInterface(host, **kwargs)
        QVBoxLayout(host).addWidget(settings)
        settings.switch_to_tab("ui")
        host.show()
        qapp.processEvents()
        page = settings.uiInterface
        assert page.card_theme.isHidden() and page.card_accent.isHidden()

        original = theme.mode
        changed = QSignalSpy(theme.changed)
        try:
            # 宿主更新共享主题，SUG 重新读取自己的配置、处理控件信号时不能再换肤。
            theme.mode = ThemeMode.LIGHT if theme.is_dark else ThemeMode.DARK
            settings.reload_from_disk()
            page.card_theme.setCurrentIndex(2 if page.card_theme.currentIndex() != 2 else 1)
            page.card_accent.setCurrentIndex(2)
            page._save_appearance()
            qapp.processEvents()
            assert len(changed) == 1
            assert not local_applies
            assert not page._appearance_timer.isActive()
            assert not host.findChildren(ui_motion._TransitionLayer)
        finally:
            theme.mode = original

    def test_apply_theme_setting_noop_in_embedded(self, qapp):
        """embedded + 任何 ui.theme 值，调 _apply_theme_setting 不应：
        - 改变 qfluentwidgets ``qconfig`` 的 theme
        - 改变 ``QApplication.palette().color(Window)``
        """
        from PyQt6.QtWidgets import QApplication
        from qfluentwidgets import qconfig

        p = MockProvider()
        p.main = {"ui": {"theme": "dark"}}
        si = self._make_settings_interface(qapp, p)

        # 捕获改动前状态
        before_theme = qconfig.theme
        before_window = QApplication.instance().palette().color(
            QApplication.instance().palette().ColorRole.Window
        )

        # 直接调本方法（不依赖 _do_auto_save 时序）
        si._apply_theme_setting()

        # 断言：embedded 路径下 noop
        assert qconfig.theme == before_theme, (
            "embedded SUG 不应修改 qfluentwidgets 全局 Theme（已写入 EMBEDDING.md §5）"
        )
        after_window = QApplication.instance().palette().color(
            QApplication.instance().palette().ColorRole.Window
        )
        assert after_window == before_window, (
            "embedded SUG 不应修改 QApplication palette（会污染宿主）"
        )

    def test_ui_settings_card_theme_hidden_in_embedded(self, qapp):
        """ui_settings 子页面在 embedded 模式应隐藏 ``card_theme``。"""
        from types import SimpleNamespace
        from strange_uta_game.frontend.settings.sub_interfaces.ui_settings import (
            UISubInterface,
        )

        page = UISubInterface()
        embedded_settings = SimpleNamespace(
            _provider=object(),
            get=lambda k, d=None: d,
        )
        page.load_settings(embedded_settings)
        assert page.card_theme.isHidden()

    def test_ui_settings_card_theme_visible_in_standalone(self, qapp):
        """standalone 应继续显示主题卡（红线：standalone 行为不变）。"""
        from types import SimpleNamespace
        from strange_uta_game.frontend.settings.sub_interfaces.ui_settings import (
            UISubInterface,
        )

        page = UISubInterface()
        standalone_settings = SimpleNamespace(
            _provider=None,
            get=lambda k, d=None: d,
        )
        page.load_settings(standalone_settings)
        assert not page.card_theme.isHidden()


class TestLogsDirContract:
    """SUG_LOGS_DIR 契约：嵌入宿主把日志（ai_timing.log / crash.log）收进
    自己的数据目录；不设时行为与 standalone 完全一致。"""

    def test_env_var_takes_priority(self, tmp_path, monkeypatch):
        from strange_uta_game import app_dirs

        custom = tmp_path / "host-logs"
        monkeypatch.setenv("SUG_LOGS_DIR", str(custom))
        assert app_dirs.logs_dir() == custom
        assert custom.is_dir()  # 已确保存在

    def test_ailog_follows_env_var(self, tmp_path, monkeypatch):
        from strange_uta_game.backend.application.ai_timing.ailog import (
            ai_log_path,
            ailog,
        )

        # conftest 为整个会话设了 SUG_AI_TIMING_LOG（worker 精确路径，
        # 优先级更高）；这里验证的是「无精确路径时跟随目录变量」
        monkeypatch.delenv("SUG_AI_TIMING_LOG", raising=False)
        custom = tmp_path / "host-logs"
        monkeypatch.setenv("SUG_LOGS_DIR", str(custom))
        assert ai_log_path() == custom / "ai_timing.log"
        ailog("contract", "写入宿主目录")
        assert (custom / "ai_timing.log").is_file()

    def test_worker_path_marker_lower_priority_than_ailog_env(
        self, tmp_path, monkeypatch
    ):
        """SUG_AI_TIMING_LOG（worker 内部机制）优先于 SUG_LOGS_DIR：
        宿主侧已解析好的绝对路径不被目录级变量改写。"""
        from strange_uta_game.backend.application.ai_timing.ailog import (
            ai_log_path,
        )

        exact = tmp_path / "exact" / "ai_timing.log"
        monkeypatch.setenv("SUG_LOGS_DIR", str(tmp_path / "host-logs"))
        monkeypatch.setenv("SUG_AI_TIMING_LOG", str(exact))
        assert ai_log_path() == exact


def test_embedded_settings_create_only_requested_tabs(qapp):
    from strange_uta_game.frontend.settings.settings_interface import SettingsInterface

    provider = MockProvider()
    provider.main = {"audio": {"default_volume": 41}, "auto_save": {"backup_count": 32}}
    settings = SettingsInterface(settings_provider=provider, embedded=True)
    try:
        assert not settings._tabs
        settings.switch_to_tab("auto_check")
        assert list(settings._tabs) == ["auto_check"]
        assert settings.stackedWidget.currentWidget() is settings.autoCheckInterface
        settings.switch_to_tab("playback")
        player = settings.playbackInterface
        assert player.card_volume.value() == 41
        player.card_volume.setValue(38)
        settings._do_auto_save()
        assert provider.main["auto_save"]["backup_count"] == 32
        assert provider.main["audio"]["default_volume"] == 38
        for key, _ in reversed(settings._tab_config):
            settings.switch_to_tab(key)
            assert settings.stackedWidget.currentWidget() is settings._tabs[key]
        assert settings.networkInterface is None
        assert settings.playbackInterface is player
        assert settings.stackedWidget.count() == len(settings._tab_config)
        provider.main["audio"]["default_volume"] = 54
        settings.reload_from_disk()
        assert player.card_volume.value() == 54
    finally:
        settings.close()
        settings.deleteLater()


def test_standalone_settings_preload_reuses_manually_opened_tab(qapp, monkeypatch):
    from PyQt6.QtCore import QTimer
    from strange_uta_game.frontend.settings.settings_interface import SettingsInterface

    monkeypatch.setattr(SettingsInterface, "_apply_theme_setting", lambda self: None)
    settings = SettingsInterface(settings_provider=MockProvider(), embedded=False)
    try:
        settings.switch_to_tab("network")
        network = settings.networkInterface
        # Drive the timer callbacks explicitly without depending on wall time.
        with monkeypatch.context() as patch:
            patch.setattr(QTimer, "singleShot", lambda *args: None)
            for _ in settings._tab_config:
                settings._preload()
        assert settings.networkInterface is network
        assert settings.stackedWidget.currentWidget() is network
        assert settings.stackedWidget.count() == len(settings._tab_config)
    finally:
        settings.deleteLater()


def test_embedded_shortcut_rows_keep_unseen_bindings_and_conflicts(qtbot, monkeypatch):
    from PyQt6.QtCore import QPoint
    from strange_uta_game.frontend.settings.settings_interface import SettingsInterface
    from strange_uta_game.frontend.settings.sub_interfaces.shortcut import InfoBar

    provider = MockProvider()
    custom = "CTRL+E:short,ALT+F10:long"
    provider.main = {
        "shortcuts": {mode: {"quick_export": custom} for mode in ("timing_mode", "edit_mode")},
        "ui": {"f2_ruby_editor_mode": "classic"},
    }
    settings = SettingsInterface(settings_provider=provider, embedded=True)
    qtbot.addWidget(settings)
    settings.resize(1080, 720)
    settings.switch_to_tab("shortcut")
    settings.show()
    page = settings.shortcutInterface
    cards = page._shortcut_cards["timing_mode"]
    play = cards["play_pause"]
    qtbot.waitUntil(lambda: "volume_up" in cards)
    assert play.isVisible()
    assert "select_all" not in cards and "quick_export" not in cards
    warnings = []
    monkeypatch.setattr(InfoBar, "warning", lambda **kwargs: warnings.append(kwargs))
    for value in ("CTRL+A:long", "ALT+F10:long"):
        page._on_shortcut_changed(play, value)
    assert len(warnings) == 2
    assert not settings._auto_save_timer.isActive()

    play.setValue("F11:short")
    settings._do_auto_save()
    for mode in ("timing_mode", "edit_mode"):
        assert provider.main["shortcuts"][mode]["quick_export"] == custom
        assert provider.main["shortcuts"][mode]["play_pause"] == "F11:short"
    assert provider.main["ui"]["f2_ruby_editor_mode"] == "classic"

    bar = page.verticalScrollBar()
    initial_max = bar.maximum()
    targets = {
        row[0]: slot.mapTo(page.scrollWidget, QPoint()).y()
        for slot, row in page._pending_rows.items()
    }
    for key in ("select_all", "edit_ruby", "quick_export"):
        bar.setValue(targets[key])
        qtbot.waitUntil(lambda: key in cards and cards[key].isVisible())
        assert not cards[key].visibleRegion().isEmpty()
    assert not cards["select_all"].btn_key1.isEnabled()
    assert page.card_f2_ruby_editor.currentIndex() == 1
    assert cards["quick_export"].value() == custom
    bar.setValue(0)
    qtbot.waitUntil(lambda: not page._fill_timer.isActive())
    assert bar.maximum() == initial_max
    assert cards["play_pause"] is play and play.value() == "F11:short"


def test_font_picker_filters_and_retains_selected_preview(qtbot, monkeypatch):
    from PyQt6.QtWidgets import QWidget
    from strange_uta_game.frontend.settings import font_picker_dialog as picker

    names = [("Arial", "Arial", "arial"), ("Yu Gothic", "游ゴシック", "yu gothic 游ゴシック")]
    monkeypatch.setattr(picker, "font_picker_entries", lambda: names)
    parent = QWidget()
    qtbot.addWidget(parent)
    dialog = picker.FontPickerDialog("Yu Gothic", parent=parent)
    assert dialog.listWidget.uniformItemSizes()
    assert dialog.listWidget.currentItem().font().family() == "Yu Gothic"
    dialog.searchEdit.setText("游")
    assert dialog.listWidget.count() == 1
    assert dialog.listWidget.currentItem().text() == "游ゴシック"
    dialog.searchEdit.clear()
    assert dialog.listWidget.currentRow() == 1
    assert dialog.selected_family() == "Yu Gothic"


def test_idle_tabs_can_be_opened_mid_build_without_saving_unvisited_values(qtbot):
    from strange_uta_game.frontend.settings.settings_interface import SettingsInterface

    provider = MockProvider()
    provider.main = {"audio": {"default_volume": 43}, "llm_ruby": {"model": "preserve me"}}
    settings = SettingsInterface(settings_provider=provider, embedded=True)
    qtbot.addWidget(settings)
    steps = settings.prepare_embedded_tabs()
    next(steps)
    player, _ = settings._prepared["playback"]
    assert not settings._tabs
    settings.show()
    qtbot.waitUntil(player.isVisible)
    assert settings.playbackInterface is player
    assert player.card_volume.value() == 43
    player.card_volume.setValue(45)
    for _ in steps:
        pass
    assert list(settings._tabs) == ["playback"]
    assert settings.stackedWidget.count() == 1
    assert all(not page.isVisible() for page, _ in settings._prepared.values())
    settings._do_auto_save()
    assert provider.main["audio"]["default_volume"] == 45
    assert provider.main["llm_ruby"]["model"] == "preserve me"
    for key in ("ui", "timing", "dictionary"):
        page, _ = settings._prepared[key]
        settings.switch_to_tab(key)
        qtbot.waitUntil(page.isVisible)
        assert settings.stackedWidget.currentWidget() is page
    assert settings.dictionaryInterface._llm_model_edit.text() == "preserve me"
    assert not settings._prepared


class TestHostLyricTrackImport:
    """检索页只传文本或普通行数据，宿主无需拼装 SUG 工程或访问编辑器内部。"""

    @pytest.fixture
    def sug(self, qapp, qtbot, monkeypatch, tmp_path, reset_default_provider):
        from unittest.mock import MagicMock
        from PyQt6.QtCore import Qt
        from PyQt6.QtWidgets import QVBoxLayout, QWidget
        from strange_uta_game.frontend import main_window
        from strange_uta_game.frontend.editor.timing_interface import EditorInterface
        from strange_uta_game.frontend.main_window import MainWindow

        monkeypatch.setenv("SUG_CACHE_DIR", str(tmp_path / "cache"))
        monkeypatch.setenv("SUG_LOGS_DIR", str(tmp_path / "logs"))
        engine = MagicMock()
        engine.is_playing.return_value = False
        engine.get_position_ms.return_value = (
            engine.get_display_position_ms.return_value
        ) = 0
        engine.get_duration_ms.return_value = 0
        monkeypatch.setattr(
            main_window, "set_visibility_override", lambda visible: None
        )
        monkeypatch.setattr(MainWindow, "_make_audio_engine", lambda self: engine)
        for method in (
            "_setup_default_output_device_monitor",
            "_apply_audio_engine_setting",
            "_clear_llm_logs",
            "_schedule_network_dict_auto_update",
        ):
            monkeypatch.setattr(MainWindow, method, lambda self: None)
        monkeypatch.setattr(EditorInterface, "_init_keysound", lambda self: None)
        host = QWidget()
        host.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        qtbot.addWidget(host)
        host.resize(1380, 850)
        page = MainWindow.for_embedding(host, settings_provider=MockProvider())
        QVBoxLayout(host).addWidget(page)
        host.show()
        page.show()
        qapp.processEvents()
        try:
            yield page
        finally:
            page.close()

    @staticmethod
    def submit(qtbot, sug, *args, success=True, **kwargs):
        with qtbot.waitSignal(sug.lyric_tracks_import_finished, timeout=6000) as signal:
            assert sug.import_lyric_tracks(*args, **kwargs), (
                sug.last_lyric_tracks_import_error
            )
        ok, message, ids = signal.args
        assert ok is success, message
        assert bool(ids) is success
        assert sug.editorInterface._file_loader._lyric_thread is None
        return ids, message

    def test_host_lyric_focus_round_trip(self, qtbot, sug):
        reports = []
        sug.lyric_focus_reported.connect(lambda *pos: reports.append(pos))
        assert sug.current_lyric_focus() is None
        assert not sug.report_lyric_focus()
        assert not sug.jump_to_lyric_line(0, 0)
        self.submit(qtbot, sug, "甲\n乙\n丙", translation=["A", None, "C"])
        editor = sug.editorInterface
        qtbot.waitUntil(lambda: not editor.is_ruby_analysis_in_progress(), timeout=6000)
        editor._project.tracks[1].visible = False
        sug.switchTo(sug.exportInterface)
        assert sug.jump_to_lyric_line(1, 2, switch_to_editor=False)
        assert sug.stackedWidget.currentWidget() is sug.exportInterface
        assert editor._project.tracks[1].visible
        assert editor.preview._scroll_target_line == 2
        assert sug.current_lyric_focus() == (1, 2)
        assert not reports
        assert sug.report_lyric_focus()
        assert reports == [(1, 2)]
        assert sug.jump_to_lyric_line(1, 1)
        assert sug.stackedWidget.currentWidget() is editor
        assert sug.current_lyric_focus() == (1, 1)
        for pos in [(-1, 1), (0, -1), (2, 0), (0, 3), (True, 1), (0, 1.5)]:
            assert not sug.jump_to_lyric_line(*pos)
            assert sug.current_lyric_focus() == (1, 1)
        assert sug.jump_to_lyric_line(0, 0)
        editor.preview.set_focus_position(2, 0)
        assert sug.current_lyric_focus() == (0, 2)

    def test_nicokara_tags_belong_to_the_saved_project(self, qtbot, sug, tmp_path, monkeypatch):
        from strange_uta_game.backend.infrastructure.persistence.sug_io import SugProjectParser
        from strange_uta_game.frontend.settings.nicokara_dialog import NicokaraTagsDialog

        self.submit(qtbot, sug, ["第一首"])
        qtbot.waitUntil(lambda: not sug.editorInterface.is_ruby_analysis_in_progress())
        labels = {"title": "第一首", "tagging_by": "甲", "custom": ["@Foo=1"]}
        monkeypatch.setattr(NicokaraTagsDialog, "exec", lambda dialog: dialog.DialogCode.Accepted)
        monkeypatch.setattr(NicokaraTagsDialog, "get_tag_data", lambda dialog: labels)
        sug.exportInterface.btn_tags.click()
        path = str(tmp_path / "first.sug")
        with qtbot.waitSignal(sug.project_save_finished, timeout=6000):
            assert sug._store.save(path)

        sug.editorInterface._on_new_project()
        self.submit(qtbot, sug, ["第二首"])
        qtbot.waitUntil(lambda: not sug.editorInterface.is_ruby_analysis_in_progress())
        assert sug.export_to_next_payload()["nicokara_tags"] == {}
        assert SugProjectParser.load(path).nicokara_tags == labels
        assert not AppSettings().get("nicokara_tags")

    def test_search_text_translation_and_round_trip(self, qtbot, sug, tmp_path):
        from strange_uta_game.backend.application.lyric_tracks import row_times
        from strange_uta_game.backend.infrastructure.persistence.sug_io import (
            SugProjectParser,
        )

        original = (
            "[00:00.000]<00:00.000>風<00:00.200>の<00:00.400>中<00:00.600>で<00:00.920>\n"
            "[00:02.000]君の声が\n[00:04.000]遠く響く"
        )
        ids, _ = self.submit(
            qtbot,
            sug,
            original,
            translation=["在风之中", None, "远远回响"],
            extra_tracks={"读音": "  かぜの　なかで  \r\nきみのこえが"},
            copy_translation_times=True,
        )
        snapshot = sug.export_to_next_payload()
        project = snapshot["project"]
        a, b, c = project.tracks
        assert ids == [a.id, b.id, c.id]
        assert [a.name, b.name, c.name] == ["主轴", "中文翻译", "读音"]
        assert project.active_track_id == project.primary_track_id == a.id
        assert [ch.timestamps for ch in a.sentences[0].characters] == [
            [0],
            [200],
            [400],
            [600],
        ]
        assert [row.text for row in b.sentences] == ["在风之中", "", "远远回响"]
        assert [row_times(row) for row in b.sentences] == [
            (0, 920),
            (2000, None),
            (4000, None),
        ]
        assert [row.text for row in c.sentences] == [
            "  かぜの　なかで  ",
            "きみのこえが",
        ]
        assert row_times(c.sentences[0]) == (None, None)
        assert [x["track_id"] for x in snapshot["track_plan"]["outputs"]] == ids
        assert (
            sug.editorInterface.track_bar.tabs.count() == 3
            and sug.has_unsaved_changes()
        )
        assert sug._timing_service.can_undo()
        sug.editorInterface._on_undo()
        assert len(sug._store.project.tracks) == 1 and not sug._store.project.sentences
        sug.editorInterface._on_redo()
        assert [t.id for t in sug._store.project.tracks] == ids
        path = str(tmp_path / "handoff.sug")
        with qtbot.waitSignal(sug.project_save_finished, timeout=6000):
            assert sug._store.save(path)
        reopened = SugProjectParser.load(path)
        assert [t.id for t in reopened.tracks] == ids
        assert row_times(reopened.tracks[1].sentences[1]) == (2000, None)

    def test_only_main_source_triggers_auto_ruby(self, qtbot, sug, monkeypatch):
        editor = sug.editorInterface
        calls = []
        monkeypatch.setattr(
            editor,
            "_auto_analyze_rubies",
            lambda **kwargs: calls.append(
                (kwargs, editor._import_auto_ruby_track_id)
            ),
        )

        ids, _ = self.submit(
            qtbot,
            sug,
            "中文原文",
            translation="中文译文",
            extra_tracks={"读音": "よみ"},
        )
        assert calls == [(
            {"only_noruby": True, "auto_detect_chinese": True},
            ids[0],
        )]
        assert editor._import_auto_ruby_track_id is None

        # 只追加译文或其他辅助轴时不把译文当作原文自动注音。
        self.submit(qtbot, sug, translation="追加译文", mode="append")
        self.submit(qtbot, sug, extra_tracks={"读音续": "よみ"}, mode="append")
        assert len(calls) == 1

        # append 传入原文同样分析这次新增的原文轴，而不是仍留在旧轴上。
        added, _ = self.submit(qtbot, sug, "追加原文", mode="append")
        assert calls[-1][1] == added[0]
        assert len(calls) == 2
        replaced, _ = self.submit(qtbot, sug, "替换后的原文", mode="replace")
        assert calls[-1] == (
            {"only_noruby": True, "auto_detect_chinese": True},
            replaced[0],
        )
        assert len(calls) == 3

    def test_auto_ruby_lands_on_main_after_next_append(self, qtbot, sug, monkeypatch):
        from threading import Event, get_ident

        from strange_uta_game.backend.domain.models import Ruby, RubyPart
        from strange_uta_game.frontend.workers import RubyAnalyzeWorker

        started = Event()
        release = Event()
        runs = []

        def delayed(worker):
            runs.append((
                worker._project.active_track_id,
                get_ident(),
                [sentence.text for sentence in worker._project.sentences],
            ))
            started.set()
            if not release.wait(10):
                worker.error.emit("timeout")
                return
            for sentence in worker._project.sentences:
                for char in sentence.characters:
                    char.set_ruby(Ruby([RubyPart("テスト")]))
            worker.finished.emit(worker._project, 0)

        monkeypatch.setattr(RubyAnalyzeWorker, "run", delayed)
        editor = sug.editorInterface
        ids, _ = self.submit(qtbot, sug, "中文歌词", translation="中文译文")
        main_id, translation_id = ids
        qtbot.waitUntil(started.is_set, timeout=5000)
        assert runs == [(main_id, runs[0][1], ["中文歌词"])]
        assert runs[0][1] != get_ident()

        # 自动注音还在后台时宿主继续追加一条轴：新轴进入编辑状态。
        appended, _ = self.submit(qtbot, sug, translation="追加译文", mode="append")
        project = sug._store.project
        assert project.active_track_id == appended[0]
        assert runs and len(runs) == 1  # 译文不触发自动注音
        assert all(
            char.ruby is None
            for char in project.track_by_id(main_id).sentences[0].characters
        )

        release.set()
        qtbot.waitUntil(
            lambda: not editor.is_ruby_analysis_in_progress(), timeout=5000
        )
        main = project.track_by_id(main_id)
        assert main.sentences[0].characters[0].ruby.text == "テスト"
        assert project.active_track_id == appended[0]
        assert all(char.ruby is None for char in project.sentences[0].characters)
        assert project.track_by_id(translation_id).sentences[0].characters[0].ruby is None

        # 与普通导入的自动注音一致：独立撤销/重做，只改原主轴，不切走编辑轴。
        editor._on_undo()
        assert all(
            char.ruby is None
            for char in project.track_by_id(main_id).sentences[0].characters
        )
        assert project.active_track_id == appended[0]
        editor._on_redo()
        assert project.track_by_id(main_id).sentences[0].characters[0].ruby.text == "テスト"
        assert project.active_track_id == appended[0]

    def test_next_main_waits_for_running_auto_ruby(self, qtbot, sug, monkeypatch):
        from threading import Event

        from strange_uta_game.backend.domain.models import Ruby, RubyPart
        from strange_uta_game.frontend.workers import RubyAnalyzeWorker

        first_started = Event()
        release_first = Event()
        runs = []

        def delayed(worker):
            text = worker._project.sentences[0].text
            runs.append((worker._project.active_track_id, text))
            if text == "中文甲":
                first_started.set()
                if not release_first.wait(10):
                    worker.error.emit("timeout")
                    return
            for sentence in worker._project.sentences:
                for char in sentence.characters:
                    char.set_ruby(Ruby([RubyPart("テスト")]))
            worker.finished.emit(worker._project, 0)

        monkeypatch.setattr(RubyAnalyzeWorker, "run", delayed)
        editor = sug.editorInterface
        first_ids, _ = self.submit(qtbot, sug, "中文甲", translation="译文甲")
        qtbot.waitUntil(first_started.is_set, timeout=5000)
        assert runs == [(first_ids[0], "中文甲")]

        # 上一条原文仍在注音时追加新的原文轴：保留新轴，等旧任务结束后再分析它，
        # 而不是把两个任务并行写回或把后一条的请求吞掉。
        second_ids, _ = self.submit(qtbot, sug, "中文乙", mode="append")
        assert runs == [(first_ids[0], "中文甲")]
        assert sug._store.project.active_track_id == second_ids[0]
        release_first.set()
        qtbot.waitUntil(
            lambda: not editor.is_ruby_analysis_in_progress()
            and len(runs) == 2,
            timeout=5000,
        )
        project = sug._store.project
        assert [track_id for track_id, _ in runs] == [first_ids[0], second_ids[0]]
        assert project.track_by_id(first_ids[0]).sentences[0].characters[0].ruby.text == "テスト"
        assert project.track_by_id(second_ids[0]).sentences[0].characters[0].ruby.text == "テスト"
        assert project.active_track_id == second_ids[0]

    def test_grouping_is_scoped_to_each_track(self, qtbot, sug):
        rows = [
            dict(text=word, singer=name, start_ms=i * 1200, end_ms=i * 1200 + 900)
            for i, (word, name) in enumerate(
                zip(("日", "月", "星"), ("主歌", "和声1", "和声2"))
            )
        ]
        ids, _ = self.submit(
            qtbot,
            sug,
            rows,
            main_name="A",
            extra_tracks={"B": rows},
            split_by_singer=True,
        )
        payload = sug.export_to_next_payload()
        outputs = payload["track_plan"]["outputs"]
        assert len(ids) == 2 and len(outputs) == 6
        singers = payload["project"].singers
        assert [s.backend_number for s in singers] == [1, 2, 3, 4]
        assert [s.name for s in singers[1:]] == ["主歌", "和声1", "和声2"]
        assert [o["name"] for o in outputs] == [
            "A_主歌",
            "A_和声1",
            "A_和声2",
            "B_主歌",
            "B_和声1",
            "B_和声2",
        ]
        assert len({o["group_id"] for o in outputs}) == 6
        assert outputs[0]["is_primary"] and sum(o["is_primary"] for o in outputs) == 1
        assert [o["singer_ids"] for o in outputs[:3]] == [
            o["singer_ids"] for o in outputs[3:]
        ]
        sug.editorInterface._on_undo()
        assert len(sug._store.project.singers) == 1
        sug.editorInterface._on_redo()
        assert sug.export_to_next_payload()["track_plan"] == payload["track_plan"]

    def test_append_to_existing_primary_and_explicit_replace(self, qtbot, sug):
        from strange_uta_game.backend.application.lyric_tracks import row_times

        ids, _ = self.submit(
            qtbot,
            sug,
            [dict(text="主", start_ms=0, end_ms=850), dict(text="歌", start_ms=1250)],
            translation="[01:30.00]独立",
        )
        editor, store = sug.editorInterface, sug._store
        p = store.project
        p.metadata.title = "同一首歌"
        store.restore_media_path("original.mp4")
        editor.track_bar.select(ids[1])
        assert not sug.import_lyric_tracks("不能静默覆盖")
        assert sug.last_lyric_tracks_import_error
        engine = sug._audio_engine
        engine.reset_mock()
        added, _ = self.submit(
            qtbot,
            sug,
            translation=["补译", dict(text="已有", start_ms=1880)],
            mode="append",
            copy_translation_times=True,
            switch_to_editor=False,
        )
        assert p is store.project
        assert p.primary_track_id == ids[0] and p.active_track_id == added[0]
        assert p.active_track.name == "中文翻译 (2)"
        assert row_times(p.sentences[0]) == (0, 850)
        assert row_times(p.sentences[1]) == (1880, None)
        assert row_times(p.tracks[1].sentences[0]) == (90000, None)
        assert (
            p.metadata.title == "同一首歌"
            and store.original_media_path == "original.mp4"
        )
        replaced, _ = self.submit(
            qtbot, sug, "新的原文", translation=" ", mode="replace"
        )
        assert (
            len(p.tracks) == 1
            and p.active_track_id == p.primary_track_id == replaced[0]
        )
        assert store.original_media_path == "original.mp4"
        editor._on_undo()
        assert [t.id for t in p.tracks] == ids + added
        assert p.active_track_id == added[0] and p.primary_track_id == ids[0]
        engine.load.assert_not_called()
        engine.stop.assert_not_called()
        engine.seek.assert_not_called()

    def test_atomic_rejection_cannot_erase_previous_content(self, qtbot, sug):
        from strange_uta_game.backend.infrastructure.persistence.sug_io import (
            SugProjectParser,
        )

        assert not sug.import_lyric_tracks()
        assert not sug.import_lyric_tracks(
            "原文", translation="译词", extra_tracks={"中文翻译": "冲突"}
        )
        assert not sug.import_lyric_tracks("错误模式", mode="unknown")
        assert sug._store.project is None
        _, reason = self.submit(
            qtbot,
            sug,
            "原文",
            translation=[{"text": "乱序", "start_ms": 100, "end_ms": 20}],
            success=False,
        )
        assert "中文翻译" in reason and "1" in reason
        assert sug._store.project is None
        self.submit(qtbot, sug, "应保留", translation="保留译文")
        qtbot.waitUntil(
            lambda: not sug.editorInterface.is_ruby_analysis_in_progress(),
            timeout=15000,
        )
        p = sug._store.project
        before = SugProjectParser.serialize(p)
        history = sug._command_manager.get_undo_stack_descriptions()
        _, reason = self.submit(
            qtbot,
            sug,
            [dict(text="新歌", singer="新歌手")],
            extra_tracks={"分轴": [{"text": "坏数据", "start_ms": True}]},
            mode="replace",
            success=False,
        )
        assert "分轴" in reason and SugProjectParser.serialize(p) == before
        assert sug._command_manager.get_undo_stack_descriptions() == history

    def test_busy_payload_snapshot_and_sequential_host_calls(self, qtbot, sug):
        rows = [{"text": "修改前", "start_ms": 0, "end_ms": 900}]
        finished = []
        accepted = []

        def again(ok, message, ids):
            finished.append((ok, ids))
            if len(finished) == 1:
                accepted.append(
                    sug.import_lyric_tracks(
                        translation=[None],
                        copy_translation_times=True,
                        mode="append",
                    )
                )

        sug.lyric_tracks_import_finished.connect(again)
        assert sug.import_lyric_tracks(main=rows)
        rows[0]["text"] = "修改后"
        assert not sug.import_lyric_tracks(main="已忙")
        assert sug.last_lyric_tracks_import_error and not finished
        qtbot.waitUntil(lambda: len(finished) == 2, timeout=6000)
        assert accepted == [True]
        assert all(ok and len(ids) == 1 for ok, ids in finished)
        qtbot.waitUntil(
            lambda: not sug.editorInterface.is_ruby_analysis_in_progress(),
            timeout=15000,
        )
        project = sug._store.project
        assert [item[1][0] for item in finished] == [t.id for t in project.tracks]
        assert project.tracks[0].sentences[0].text == "修改前"
        blank = project.tracks[1].sentences[0]
        assert (
            blank.text == ""
            and blank.template_start_ms == 0
            and blank.template_end_ms == 900
        )
        sug.editorInterface._write_track_rows(0, ["后来补的翻译"])
        row = project.tracks[1].sentences[0]
        assert (
            row.characters[0].timestamps == [0]
            and row.characters[-1].sentence_end_ts == 900
        )

    @pytest.mark.parametrize("switch", [False, True])
    def test_late_batch_cannot_override_edits_or_project(self, qtbot, sug, switch):
        from strange_uta_game.backend.domain import Project, Sentence

        self.submit(qtbot, sug, "原来的歌词")
        with qtbot.waitSignal(sug.lyric_tracks_import_finished, timeout=6000) as signal:
            assert sug.import_lyric_tracks(
                "迟到的歌词", translation="迟到的翻译", mode="replace"
            )
            if switch:
                project = Project()
                sug._store.load_project(project)
            else:
                project = sug._store.project
            project.sentences = [
                Sentence.from_text("保留这次编辑", project.singers[0].id)
            ]
            sug._store.notify("lyrics")
        ok, _, ids = signal.args
        assert not ok and not ids
        assert sug._store.project is project and len(project.tracks) == 1
        assert project.sentences[0].text == "保留这次编辑"
        assert sug.editorInterface._file_loader._lyric_thread is None

    def test_hidden_axes_guard_and_project_with_audio(self, qtbot, sug):
        from strange_uta_game.backend.domain import Project, Sentence, LyricTrack

        p = Project(global_offset_ms=-80)
        store = sug._store
        store.load_project(p)
        store.restore_media_path("source.mp4")
        sug.editorInterface.preview._global_offset_ms = -80
        engine = sug._audio_engine
        engine.reset_mock()
        self.submit(qtbot, sug, "[00:01.000]主歌", translation="第一行\n\n最后一行")
        assert p is store.project and store.original_media_path == "source.mp4"
        assert p.tracks[0].sentences[0].characters[0].global_timestamps == [920]
        assert all(
            not c.timestamps for row in p.tracks[1].sentences for c in row.characters
        )
        engine.load.assert_not_called()
        engine.stop.assert_not_called()
        engine.seek.assert_not_called()
        sug.editorInterface._on_undo()
        hidden = LyricTrack(
            name="未显示的轴",
            visible=False,
            sentences=[Sentence.from_text("隐藏", p.singers[0].id)],
        )
        p.tracks.append(hidden)
        assert not p.sentences and not sug.import_lyric_tracks("不应覆盖隐藏歌词")
        assert p.tracks[1] is hidden

    def test_lrc_gaps_do_not_shift_translations(self, qtbot, sug):
        from strange_uta_game.backend.application.lyric_tracks import row_times
        from strange_uta_game.frontend.editor.timing.lyric_loader import (
            parse_lyric_content,
        )

        translation = (
            "[ti:演示]\r\n[00:00.000]一\r\n[00:01.100]\r\n\r\n[00:03.000]四\r\n"
        )
        self.submit(qtbot, sug, "A\nB\nC\nD", translation=translation)
        p = sug._store.project
        original, translated = p.tracks
        assert [r.text for r in original.sentences] == list("ABCD")
        assert [r.text for r in translated.sentences] == ["一", "", "", "四"]
        assert [row_times(r) for r in translated.sentences] == [
            (0, None),
            (1100, None),
            (None, None),
            (3000, None),
        ]
        single, *_ = parse_lyric_content(translation, p.singers[0].id)
        assert [r.text for r in single] == ["一", "四"]

    def test_timestamps_only_create_a_fillable_translation(self, qtbot, sug):
        from strange_uta_game.backend.application.lyric_tracks import row_times

        self.submit(qtbot, sug, "A\nB")
        self.submit(qtbot, sug, translation="[00:00.000]\n[00:02.000]", mode="append")
        p = sug._store.project
        assert [row_times(r) for r in p.sentences] == [(0, None), (2000, None)]
        sug.editorInterface._write_track_rows(0, ["甲", "乙"])
        assert [r.text for r in p.sentences] == ["甲", "乙"]
        assert [row_times(r) for r in p.sentences] == [(0, None), (2000, None)]

    def test_audio_loaded_before_first_project(self, qtbot, sug, tmp_path):
        store = sug._store
        assert store.project is None
        audio = str(tmp_path / "decoded.wav")
        media = str(tmp_path / "original.mp4")
        sug.editorInterface._audio_file_path = audio
        store.restore_media_path(media)
        store.set_audio_path(audio)
        engine = sug._audio_engine
        engine.get_duration_ms.return_value = 42000
        engine.reset_mock()
        self.submit(qtbot, sug, "原文", translation="译文", switch_to_editor=False)
        assert store.audio_path == audio and store.original_media_path == media
        assert sug.editorInterface._audio_file_path == audio
        assert store.project.audio_duration_ms == 42000
        engine.load.assert_not_called()
        engine.stop.assert_not_called()
        engine.seek.assert_not_called()

    def test_install_error_releases_import_slot(self, qtbot, sug, monkeypatch):
        self.submit(qtbot, sug, "未修改的主轴")
        bar = sug.editorInterface.track_bar

        def reject(*args, **kwargs):
            raise RuntimeError("无法安装")

        with monkeypatch.context() as patch:
            patch.setattr(bar, "install_tracks", reject)
            ids, reason = self.submit(
                qtbot, sug, translation="失败", mode="append", success=False
            )
            assert not ids and "无法安装" in reason
        self.submit(qtbot, sug, translation="译文", mode="append")
        assert [t.sentences[0].text for t in sug._store.project.tracks] == [
            "未修改的主轴",
            "译文",
        ]

    def test_lrc_compensation_and_explicit_row_times(self, qtbot, sug):
        from strange_uta_game.backend.application.lyric_tracks import row_times
        from strange_uta_game.backend.domain import Project

        settings = AppSettings()
        settings.set("export.software_compensation_ms", 120)
        settings.save()
        sug._store.load_project(Project(global_offset_ms=0))
        self.submit(
            qtbot,
            sug,
            "[00:01.000]<00:01.000>花<00:01.500>\n[00:02.000]月",
            translation="[00:01.100]花儿\n[00:02.200]",
            extra_tracks={"分轴": [{"text": "独立", "start_ms": 1000, "end_ms": 1500}]},
            copy_translation_times=True,
        )
        main, translation, extra = sug._store.project.tracks
        ch = main.sentences[0].characters[0]
        assert row_times(main.sentences[0]) == (880, 1380)
        assert ch.global_timestamps == [880] and ch.global_sentence_end_ts == 1380
        assert [row_times(r) for r in translation.sentences] == [
            (980, 1380),
            (2080, None),
        ]
        assert row_times(extra.sentences[0]) == (1000, 1500)
