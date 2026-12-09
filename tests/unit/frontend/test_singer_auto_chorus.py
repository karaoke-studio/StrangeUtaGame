"""演唱者管理「按符号自动识别和声」按钮。

验证：
- 点击按钮即扫描并分配；目标由下拉框选择（含「新建「和声」」哨兵），
  自动挑选（关键词演唱者）必须与实际分配对象一致；
- 已有（含被禁用的）目标演唱者会被复用并启用；
- 目标被删除后下拉回落与解析结果一致；
- 没有匹配符号时只提示、不改数据、不新建演唱者；空符号/空白符号；
- 识别符号来自设置（默认全角 / 半角圆括号，可自定义），齿轮入口可改；
- 整批操作只入一条撤销，撤销后演唱者、行级/逐字/ruby 歌手与启用态一起还原；
- 嵌入宿主 / 迷你浮窗下沿父链找到共享撤销栈与打轴编辑器，并调用预览同步；
- 注音分析进行中拒绝执行；歌词变更只刷新控件可用性、不报错。
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from PyQt6.QtCore import QEvent
from PyQt6.QtWidgets import QDialog, QWidget

import strange_uta_game.frontend.singer.singer_interface as si_mod
from strange_uta_game.backend.application import CommandManager
from strange_uta_game.backend.application.chorus_detection import (
    DEFAULT_CHORUS_BEGIN_CHARS,
    DEFAULT_CHORUS_END_CHARS,
    DEFAULT_CHORUS_SINGER_NAME,
)
from strange_uta_game.backend.domain import Project, Sentence, Singer
from strange_uta_game.frontend.settings.app_settings import AppSettings
from strange_uta_game.frontend.settings.sub_interfaces.timing import TimingSubInterface
from strange_uta_game.frontend.singer.singer_interface import (
    ChorusSymbolsDialog,
    SingerManagerInterface,
)


class _InfoBarRecorder:
    calls: list = []

    @classmethod
    def warning(cls, **kw):
        cls.calls.append(("warning", kw))

    @classmethod
    def error(cls, **kw):
        cls.calls.append(("error", kw))

    @classmethod
    def success(cls, **kw):
        cls.calls.append(("success", kw))

    @classmethod
    def info(cls, **kw):
        cls.calls.append(("info", kw))


class _MemoryProvider:
    """独立内存 settings provider，避免测试写共享 config。"""

    def __init__(self):
        self.data: dict = {}

    def load(self) -> dict:
        return dict(self.data)

    def save(self, data: dict) -> None:
        self.data = dict(data)


@pytest.fixture(autouse=True)
def _restore_auto_chorus_target():
    """每个用例恢复上一次目标记忆，避免互相污染。"""
    settings = AppSettings()
    previous = settings.get("auto_chorus.target_name", "")
    yield
    settings.set("auto_chorus.target_name", previous)
    settings.save()


def _make_page(qapp, *texts: str) -> tuple[SingerManagerInterface, Project, Singer]:
    default = Singer(name="主唱", color="#FF0000", is_default=True)
    project = Project(singers=[default])
    project.sentences = [Sentence.from_text(text, default.id) for text in texts]
    page = SingerManagerInterface()
    page.set_project(project)
    return page, project, default


def _harmony_singers(project: Project) -> list[Singer]:
    return [
        singer
        for singer in project.singers
        if singer.name == DEFAULT_CHORUS_SINGER_NAME
    ]


def _select_target(page: SingerManagerInterface, singer: Singer) -> None:
    index = page.combo_auto_chorus_target.findData(singer.id)
    assert index >= 0
    page.combo_auto_chorus_target.setCurrentIndex(index)


def test_button_creates_singer_and_assigns(qapp, monkeypatch):
    monkeypatch.setattr(si_mod, "InfoBar", _InfoBarRecorder)
    _InfoBarRecorder.calls.clear()
    page, project, default = _make_page(qapp, "あ（い）う")

    # 没有合适的已有演唱者时，下拉默认停在「新建「和声」」。
    assert page.combo_auto_chorus_target.currentData() == si_mod._CHORUS_NEW_TARGET

    page.btn_auto_chorus.click()

    harmony = _harmony_singers(project)
    assert len(harmony) == 1
    assert [ch.singer_id for ch in project.sentences[0].characters] == [
        default.id,
        harmony[0].id,
        harmony[0].id,
        harmony[0].id,
        default.id,
    ]
    # 执行后下拉选中刚创建的演唱者。
    assert page.combo_auto_chorus_target.currentData() == harmony[0].id
    success = [kw for kind, kw in _InfoBarRecorder.calls if kind == "success"]
    assert success, "执行成功应弹通知"
    assert DEFAULT_CHORUS_SINGER_NAME in success[0]["content"]


def test_auto_pick_keyword_target_is_used(qapp, monkeypatch):
    """自动挑选显示的「コーラス」必须就是实际接收者，不能另建「和声」。"""
    monkeypatch.setattr(si_mod, "InfoBar", _InfoBarRecorder)
    _InfoBarRecorder.calls.clear()
    page, project, _default = _make_page(qapp, "（い）")
    chorus = Singer(name="コーラス", color="#00FF00")
    project.singers.append(chorus)
    page._refresh_list()

    assert page.combo_auto_chorus_target.currentData() == chorus.id
    page.btn_auto_chorus.click()

    assert project.sentences[0].characters[1].singer_id == chorus.id
    assert not _harmony_singers(project), "自动挑选到关键词演唱者时不应再新建"


def test_button_uses_selected_target(qapp, monkeypatch):
    monkeypatch.setattr(si_mod, "InfoBar", _InfoBarRecorder)
    _InfoBarRecorder.calls.clear()
    page, project, _default = _make_page(qapp, "（い）")
    backing = Singer(name="伴唱", color="#00FF00")
    project.singers.append(backing)
    page._refresh_list()

    _select_target(page, backing)
    page.btn_auto_chorus.click()

    assert project.sentences[0].characters[1].singer_id == backing.id
    assert not _harmony_singers(project), "明确选择目标时不应再新建「和声」"


def test_existing_disabled_harmony_singer_reused_and_enabled(qapp, monkeypatch):
    monkeypatch.setattr(si_mod, "InfoBar", _InfoBarRecorder)
    _InfoBarRecorder.calls.clear()
    page, project, _default = _make_page(qapp, "（い）")
    project.singers.append(
        Singer(name=DEFAULT_CHORUS_SINGER_NAME, color="#00FF00", enabled=False)
    )
    page._refresh_list()

    # 下拉默认选中已有的「和声」（即便被禁用）。
    assert (
        _harmony_singers(project)[0].id == page.combo_auto_chorus_target.currentData()
    )

    page.btn_auto_chorus.click()

    harmony = _harmony_singers(project)
    assert len(harmony) == 1, "已有同名演唱者不应再新建一个"
    assert harmony[0].enabled is True
    assert project.sentences[0].characters[1].singer_id == harmony[0].id


def test_no_symbol_pair_keeps_singers(qapp, monkeypatch):
    monkeypatch.setattr(si_mod, "InfoBar", _InfoBarRecorder)
    _InfoBarRecorder.calls.clear()
    page, project, _default = _make_page(qapp, "あいう")

    page.btn_auto_chorus.click()

    assert [s.name for s in project.singers] == ["主唱"]
    notices = [kw for kind, kw in _InfoBarRecorder.calls if kind == "success"]
    assert notices and notices[0]["title"] == "没有找到和声"


def test_empty_symbols_warns(qapp, monkeypatch):
    monkeypatch.setattr(si_mod, "InfoBar", _InfoBarRecorder)
    _InfoBarRecorder.calls.clear()
    page, project, default = _make_page(qapp, "（い）")
    monkeypatch.setattr(page, "_auto_chorus_symbols", lambda: ("", ""))

    page.btn_auto_chorus.click()

    warnings = [kw for kind, kw in _InfoBarRecorder.calls if kind == "warning"]
    assert warnings and "识别符号" in warnings[0]["title"]
    assert [ch.singer_id for ch in project.sentences[0].characters] == [
        default.id,
        default.id,
        default.id,
    ]


def test_custom_symbols_from_settings(qapp, monkeypatch):
    monkeypatch.setattr(si_mod, "InfoBar", _InfoBarRecorder)
    _InfoBarRecorder.calls.clear()
    page, project, _default = _make_page(qapp, "あ【い】う")
    settings = AppSettings()
    previous = (
        settings.get("auto_chorus.begin_chars", DEFAULT_CHORUS_BEGIN_CHARS),
        settings.get("auto_chorus.end_chars", DEFAULT_CHORUS_END_CHARS),
    )
    settings.set("auto_chorus.begin_chars", "【")
    settings.set("auto_chorus.end_chars", "】")
    try:
        page.btn_auto_chorus.click()
    finally:
        settings.set("auto_chorus.begin_chars", previous[0])
        settings.set("auto_chorus.end_chars", previous[1])
        settings.save()

    harmony = _harmony_singers(project)
    assert harmony
    assert project.sentences[0].characters[2].singer_id == harmony[0].id


def test_symbols_whitespace_is_normalized(qapp, monkeypatch):
    monkeypatch.setattr(si_mod, "InfoBar", _InfoBarRecorder)
    _InfoBarRecorder.calls.clear()
    page, project, _default = _make_page(qapp, "あ（い）う")
    settings = AppSettings()
    previous = (
        settings.get("auto_chorus.begin_chars", DEFAULT_CHORUS_BEGIN_CHARS),
        settings.get("auto_chorus.end_chars", DEFAULT_CHORUS_END_CHARS),
    )
    settings.set("auto_chorus.begin_chars", " （ ( ")
    settings.set("auto_chorus.end_chars", " ）) ")
    try:
        assert page._auto_chorus_symbols() == ("（(", "）)")
        page.btn_auto_chorus.click()
    finally:
        settings.set("auto_chorus.begin_chars", previous[0])
        settings.set("auto_chorus.end_chars", previous[1])
        settings.save()

    harmony = _harmony_singers(project)
    assert harmony
    assert project.sentences[0].characters[2].singer_id == harmony[0].id


def test_undo_restores_singers_and_sentences(qapp, monkeypatch):
    monkeypatch.setattr(si_mod, "InfoBar", _InfoBarRecorder)
    _InfoBarRecorder.calls.clear()
    page, project, default = _make_page(qapp, "あ（い）う")
    command_manager = CommandManager()
    page._timing_service = SimpleNamespace(command_manager=command_manager)

    page.btn_auto_chorus.click()
    assert command_manager.can_undo()

    command_manager.undo()

    assert [s.name for s in project.singers] == ["主唱"]
    assert all(ch.singer_id == default.id for ch in project.sentences[0].characters)


def test_undo_restores_disabled_target_and_line_singer(qapp, monkeypatch):
    monkeypatch.setattr(si_mod, "InfoBar", _InfoBarRecorder)
    _InfoBarRecorder.calls.clear()
    page, project, default = _make_page(qapp, "（全）")
    project.singers.append(
        Singer(name=DEFAULT_CHORUS_SINGER_NAME, color="#00FF00", enabled=False)
    )
    page._refresh_list()
    command_manager = CommandManager()
    page._timing_service = SimpleNamespace(command_manager=command_manager)

    page.btn_auto_chorus.click()
    harmony = _harmony_singers(project)
    assert harmony and harmony[0].enabled is True
    assert project.sentences[0].singer_id == harmony[0].id
    assert all(ch.singer_id == harmony[0].id for ch in project.sentences[0].characters)

    command_manager.undo()

    restored_harmony = _harmony_singers(project)
    assert restored_harmony and restored_harmony[0].enabled is False
    assert project.sentences[0].singer_id == default.id
    assert all(ch.singer_id == default.id for ch in project.sentences[0].characters)


def test_second_click_does_not_add_undo(qapp, monkeypatch):
    monkeypatch.setattr(si_mod, "InfoBar", _InfoBarRecorder)
    _InfoBarRecorder.calls.clear()
    page, _project, _default = _make_page(qapp, "（い）")
    command_manager = CommandManager()
    page._timing_service = SimpleNamespace(command_manager=command_manager)

    page.btn_auto_chorus.click()
    page.btn_auto_chorus.click()

    command_manager.undo()
    assert not command_manager.can_undo(), "第二次点击（无变化）不应再入撤销栈"


def test_failed_apply_rolls_back(qapp, monkeypatch):
    """apply 中途抛异常时不能留下新建演唱者/已改字符的半成品。"""
    monkeypatch.setattr(si_mod, "InfoBar", _InfoBarRecorder)
    _InfoBarRecorder.calls.clear()
    page, project, default = _make_page(qapp, "（い）")
    command_manager = CommandManager()
    page._timing_service = SimpleNamespace(command_manager=command_manager)

    def _boom(project_, spans, singer_id):
        project_.sentences[0].characters[1].singer_id = singer_id
        raise RuntimeError("boom")

    monkeypatch.setattr(si_mod, "apply_chorus_singer", _boom)
    page.btn_auto_chorus.click()

    assert [s.name for s in project.singers] == ["主唱"]
    assert all(ch.singer_id == default.id for ch in project.sentences[0].characters)
    assert not command_manager.can_undo()
    errors = [kw for kind, kw in _InfoBarRecorder.calls if kind == "error"]
    assert errors

    """迷你浮窗 / 嵌入宿主下 window() 不是 SUG 主窗口，需要沿父链找服务。"""
    host = QWidget()
    command_manager = CommandManager()
    host._timing_service = SimpleNamespace(command_manager=command_manager)
    page = SingerManagerInterface(host)
    try:
        assert page._get_shared_command_manager() is command_manager
    finally:
        page.deleteLater()
        host.deleteLater()


def test_find_timing_page_via_parent_editor_interface(qapp):
    """嵌入宿主下 SUG 主窗口不是顶层窗口，编辑器挂在 editorInterface 上。"""
    host = QWidget()
    timing = SimpleNamespace(sync_after_singers_changed=lambda: None)
    host.editorInterface = timing
    page = SingerManagerInterface(host)
    try:
        assert page._find_timing_page() is timing
    finally:
        page.deleteLater()
        host.deleteLater()


def test_sync_after_singers_changed_called(qapp, monkeypatch):
    monkeypatch.setattr(si_mod, "InfoBar", _InfoBarRecorder)
    _InfoBarRecorder.calls.clear()
    page, _project, _default = _make_page(qapp, "（い）")
    calls: list[int] = []
    fake_timing = SimpleNamespace(
        sync_after_singers_changed=lambda: calls.append(1),
        is_ruby_analysis_in_progress=lambda: False,
    )
    monkeypatch.setattr(page, "_find_timing_page", lambda: fake_timing)

    page.btn_auto_chorus.click()

    assert calls == [1], "执行成功后应同步打轴预览一次"


def test_ruby_analysis_in_progress_blocks(qapp, monkeypatch):
    monkeypatch.setattr(si_mod, "InfoBar", _InfoBarRecorder)
    _InfoBarRecorder.calls.clear()
    page, project, default = _make_page(qapp, "（い）")
    fake_timing = SimpleNamespace(is_ruby_analysis_in_progress=lambda: True)
    monkeypatch.setattr(page, "_find_timing_page", lambda: fake_timing)

    page.btn_auto_chorus.click()

    assert not _harmony_singers(project)
    warnings = [kw for kind, kw in _InfoBarRecorder.calls if kind == "warning"]
    assert warnings and "注音分析" in warnings[0]["title"]
    assert [ch.singer_id for ch in project.sentences[0].characters] == [
        default.id,
        default.id,
        default.id,
    ]


def test_auxiliary_rows_are_skipped(qapp, monkeypatch):
    monkeypatch.setattr(si_mod, "InfoBar", _InfoBarRecorder)
    _InfoBarRecorder.calls.clear()
    page, project, default = _make_page(qapp, "（主）", "（翻译）")
    project.sentences[1].aux_role = "x-translation"
    page._refresh_list()

    page.btn_auto_chorus.click()

    harmony = _harmony_singers(project)
    assert harmony
    assert project.sentences[0].characters[1].singer_id == harmony[0].id
    assert project.sentences[1].characters[1].singer_id == default.id


def test_target_deleted_falls_back_consistently(qapp, monkeypatch):
    monkeypatch.setattr(si_mod, "InfoBar", _InfoBarRecorder)
    _InfoBarRecorder.calls.clear()
    page, project, _default = _make_page(qapp, "（い）")
    backing = Singer(name="伴唱", color="#00FF00")
    project.singers.append(backing)
    page._refresh_list()
    _select_target(page, backing)

    project.singers.remove(backing)
    page._refresh_list()

    assert page._auto_chorus_target_id is None
    assert page.combo_auto_chorus_target.currentData() == si_mod._CHORUS_NEW_TARGET
    page.btn_auto_chorus.click()
    harmony = _harmony_singers(project)
    assert harmony and project.sentences[0].characters[1].singer_id == harmony[0].id


def test_combo_preserves_selection_on_list_refresh(qapp):
    page, project, _default = _make_page(qapp, "（い）")
    extra = Singer(name="伴唱", color="#00FF00")
    project.singers.append(extra)
    page._refresh_list()

    _select_target(page, extra)
    page._refresh_list()

    assert page.combo_auto_chorus_target.currentData() == extra.id


def test_target_selection_is_remembered_across_pages(qapp):
    """手动选择的目标写入应用设置，新页面/新工程按名字回填。"""
    page, project, _default = _make_page(qapp, "（い）")
    backing = Singer(name="伴唱", color="#00FF00")
    project.singers.append(backing)
    page._refresh_list()
    _select_target(page, backing)

    assert AppSettings().get("auto_chorus.target_name") == "伴唱"

    page2, project2, _default2 = _make_page(qapp, "（い）")
    second = Singer(name="伴唱", color="#00FF00")
    project2.singers.append(second)
    page2._refresh_list()

    assert page2.combo_auto_chorus_target.currentData() == second.id


def test_executed_target_is_remembered(qapp, monkeypatch):
    monkeypatch.setattr(si_mod, "InfoBar", _InfoBarRecorder)
    _InfoBarRecorder.calls.clear()
    page, _project, _default = _make_page(qapp, "（い）")

    page.btn_auto_chorus.click()

    assert AppSettings().get("auto_chorus.target_name") == DEFAULT_CHORUS_SINGER_NAME


def test_controls_disabled_without_lyrics(qapp):
    page = SingerManagerInterface()
    project = Project(singers=[Singer(name="主唱", color="#FF0000", is_default=True)])
    page.set_project(project)
    try:
        assert page.btn_auto_chorus.isEnabled() is False
        assert page.combo_auto_chorus_target.isEnabled() is True
        # 齿轮是应用级设置入口，没有工程也可用。
        assert page.btn_auto_chorus_symbols.isEnabled() is True
        project.sentences = [Sentence.from_text("（い）", project.singers[0].id)]
        page._refresh_list()
        assert page.btn_auto_chorus.isEnabled() is True
    finally:
        page.deleteLater()


def test_lyrics_change_refreshes_button_enabled(qapp):
    page = SingerManagerInterface()
    project = Project(singers=[Singer(name="主唱", color="#FF0000", is_default=True)])
    page.set_project(project)
    try:
        assert page.btn_auto_chorus.isEnabled() is False
        project.sentences = [Sentence.from_text("（い）", project.singers[0].id)]
        page._on_data_changed("lyrics")
        assert page.btn_auto_chorus.isEnabled() is True
    finally:
        page.deleteLater()


def test_language_rebuild_preserves_target(qapp, monkeypatch):
    monkeypatch.setattr(si_mod, "InfoBar", _InfoBarRecorder)
    _InfoBarRecorder.calls.clear()
    page, project, _default = _make_page(qapp, "（い）")
    extra = Singer(name="伴唱", color="#00FF00")
    project.singers.append(extra)
    page._refresh_list()
    _select_target(page, extra)

    page.changeEvent(QEvent(QEvent.Type.LanguageChange))

    assert page.combo_auto_chorus_target.currentData() == extra.id
    assert page.btn_auto_chorus.isEnabled() is True
    # 重建后的按钮仍然可用。
    page.btn_auto_chorus.click()
    assert project.sentences[0].characters[1].singer_id == extra.id


def test_symbols_dialog_roundtrip(qapp):
    dialog = ChorusSymbolsDialog("（(", "）)")
    try:
        assert dialog.symbols() == ("（(", "）)")
        dialog.begin_edit.setText("")
        assert dialog._ok_button.isEnabled() is False
        dialog.begin_edit.setText("【")
        dialog.end_edit.setText("】")
        assert dialog._ok_button.isEnabled() is True
        assert dialog.symbols() == ("【", "】")
    finally:
        dialog.deleteLater()


def test_symbols_dialog_saves_to_settings(qapp, monkeypatch):
    page, _project, _default = _make_page(qapp, "（い）")
    settings = AppSettings()
    previous = (
        settings.get("auto_chorus.begin_chars", DEFAULT_CHORUS_BEGIN_CHARS),
        settings.get("auto_chorus.end_chars", DEFAULT_CHORUS_END_CHARS),
    )
    saves: list[int] = []
    monkeypatch.setattr(AppSettings, "save", lambda self: saves.append(1))

    class _FakeDialog:
        def __init__(self, *args, **kwargs):
            pass

        def exec(self):
            return QDialog.DialogCode.Accepted

        def symbols(self):
            return " （ ( ", " ）) "

    monkeypatch.setattr(si_mod, "ChorusSymbolsDialog", _FakeDialog)
    try:
        page._on_edit_chorus_symbols()
        assert settings.get("auto_chorus.begin_chars") == "（("
        assert settings.get("auto_chorus.end_chars") == "）)"
        assert saves == [1], "接受后应落盘一次"
    finally:
        monkeypatch.undo()
        settings.set("auto_chorus.begin_chars", previous[0])
        settings.set("auto_chorus.end_chars", previous[1])
        settings.save()


def test_gear_cancel_does_not_save(qapp, monkeypatch):
    page, _project, _default = _make_page(qapp, "（い）")
    saves: list[int] = []
    monkeypatch.setattr(AppSettings, "save", lambda self: saves.append(1))

    class _CancelDialog:
        def __init__(self, *args, **kwargs):
            pass

        def exec(self):
            return QDialog.DialogCode.Rejected

    monkeypatch.setattr(si_mod, "ChorusSymbolsDialog", _CancelDialog)
    page._on_edit_chorus_symbols()
    assert saves == []


def test_symbol_save_syncs_open_settings_cards(qapp):
    """齿轮保存后回填已打开的设置页卡片，且不触发其变更信号。"""

    class _FakeCard:
        def __init__(self):
            self.value = None
            self.blocked: list[bool] = []

        def blockSignals(self, flag):
            self.blocked.append(flag)

        def setValue(self, value):
            self.value = value

    begin, end = _FakeCard(), _FakeCard()
    host = QWidget()
    host.settingInterface = SimpleNamespace(
        timingInterface=SimpleNamespace(
            card_chorus_begin=begin,
            card_chorus_end=end,
        )
    )
    page = SingerManagerInterface(host)
    try:
        page._sync_symbol_settings_cards("【", "】")
        assert (begin.value, end.value) == ("【", "】")
        assert begin.blocked == [True, False]
        assert end.blocked == [True, False]
    finally:
        page.deleteLater()
        host.deleteLater()


def test_page_scrolls_when_narrow_and_hides_when_wide(qapp):
    """内容超出窗口时出现横向滚动条，窗口够宽时自动隐藏。"""
    page, _project, _default = _make_page(qapp, "（い）")
    try:
        page.resize(500, 600)
        page.show()
        qapp.processEvents()
        bar = page._scroll_area.horizontalScrollBar()
        assert bar.maximum() > 0, "窄窗口下应有横向可滚动范围"

        page.resize(1200, 600)
        qapp.processEvents()
        assert bar.maximum() == 0, "宽窗口下不应再需要横向滚动"
    finally:
        page.deleteLater()


def test_timing_settings_roundtrip_symbols(qapp):
    provider = _MemoryProvider()
    settings = AppSettings(provider=provider)
    settings.set("auto_chorus.begin_chars", " （ ( ")
    settings.set("auto_chorus.end_chars", " ）) ")
    page = TimingSubInterface()
    try:
        page.load_settings(settings)
        assert page.card_chorus_begin.value() == "（("
        assert page.card_chorus_end.value() == "）)"

        page.card_chorus_begin.setValue(" 【 ")
        page.card_chorus_end.setValue(" 】 ")
        page.collect_settings(settings)
        assert settings.get("auto_chorus.begin_chars") == "【"
        assert settings.get("auto_chorus.end_chars") == "】"
    finally:
        page.deleteLater()


def test_menu_entry_runs_with_external_parent(qapp, monkeypatch):
    """打轴工具栏入口：提示弹在外部 parent，执行逻辑与按钮一致。"""
    monkeypatch.setattr(si_mod, "InfoBar", _InfoBarRecorder)
    _InfoBarRecorder.calls.clear()
    page, project, _default = _make_page(qapp, "（い）")
    external_parent = QWidget()
    try:
        page.run_auto_chorus_from_menu(parent=external_parent)
        assert _harmony_singers(project)
        success = [kw for kind, kw in _InfoBarRecorder.calls if kind == "success"]
        assert success and success[0]["parent"] is external_parent
    finally:
        external_parent.deleteLater()


def test_settings_defaults_match_backend_constants(qapp):
    defaults = AppSettings.DEFAULT_SETTINGS["auto_chorus"]
    assert defaults["begin_chars"] == DEFAULT_CHORUS_BEGIN_CHARS
    assert defaults["end_chars"] == DEFAULT_CHORUS_END_CHARS
    assert defaults["target_name"] == ""
