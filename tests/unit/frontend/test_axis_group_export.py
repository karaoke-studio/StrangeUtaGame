"""导出页和快捷导出的字幕分组拆分测试。

覆盖导出页「修改分组...」写回后，普通「导出」按钮的按组拆分行为：
- 多组：按组导出多个文件，文件名追加 ``_分组名``；
- 每组文件按该组演唱者过滤内容；
- @Emoji 标签按该组实际演唱者的触发词过滤；
- 主分组文件携带完整标签信息（@Title / 非 @Emoji custom），非主分组
  只带本组 @Emoji（计时字段保留）。
"""

from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import pytest
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QFileDialog, QWidget

from strange_uta_game.backend.domain import (
    Project,
    Ruby,
    RubyPart,
    Singer,
    Sentence,
    AxisGroup,
)
from strange_uta_game.backend.infrastructure.exporters import get_all_exporters
from strange_uta_game.backend.infrastructure.parsers.ttml_parser import (
    TTMLParser,
)
from strange_uta_game.frontend.export.export_interface import (
    ExportInterface,
    build_axis_tag_data,
)
from strange_uta_game.frontend.settings.settings_interface import AppSettings

FMT_NICOKARA_RUBY = "Nicokara (带注音)"


def _drain_export(page, qapp, timeout_s: float = 30.0) -> None:
    """等待后台导出线程完成并处理完回城信号（导出已移入 QThread）。"""
    import time

    deadline = time.monotonic() + timeout_s
    while getattr(page, "_exporting", False) and time.monotonic() < deadline:
        qapp.processEvents()
        thread = getattr(page, "_export_thread", None)
        if thread is not None:
            thread.wait(50)
    qapp.processEvents()
    thread = getattr(page, "_export_thread", None)
    if thread is not None:
        thread.wait(5000)
    assert getattr(page, "_exporting", False) is False, "导出线程超时未完成"


@pytest.fixture(autouse=True)
def _restore_export_settings():
    """测试后还原默认格式、输出目录和 Nicokara 标签。"""
    settings = AppSettings()
    original = settings.get("nicokara_tags")
    export_settings = deepcopy(settings.get("export"))
    yield
    settings.set("nicokara_tags", original if original is not None else {})
    settings.set("export", export_settings)
    settings.save()


def _timed_sentence(text: str, singer_id: str) -> Sentence:
    sentence = Sentence.from_text(text, singer_id)
    for i, ch in enumerate(sentence.characters):
        ch.singer_id = singer_id
        ch.set_check_count(1, force=True)
        ch.add_timestamp(1000 + i * 500)
    sentence.characters[-1].set_sentence_end_ts(1000 + len(sentence.characters) * 500)
    return sentence


def _make_page(qapp, tmp_path) -> tuple:
    project = Project(
        singers=[
            Singer(name="A", color="#FF0000", is_default=True),
            Singer(name="B", color="#00FF00"),
        ]
    )
    a, b = project.singers[0].id, project.singers[1].id
    project.add_sentence(_timed_sentence("あいう", a))
    project.add_sentence(_timed_sentence("えお", b))

    page = ExportInterface()
    page.set_project(project)
    page.line_output.setText(str(tmp_path))
    page.line_filename.setText("song")

    # 选中 Nicokara（带注音）
    for i in range(page.format_list.count()):
        item = page.format_list.item(i)
        if item.data(Qt.ItemDataRole.UserRole) == FMT_NICOKARA_RUBY:
            page.format_list.setCurrentRow(i)
            break
    else:
        pytest.fail(f"找不到格式 {FMT_NICOKARA_RUBY}")

    # 配置 Nicokara 标签：元数据 + 两位演唱者的 @Emoji + 一条非 @Emoji custom
    settings = AppSettings()
    settings.set(
        "nicokara_tags",
        {
            "title": "曲名",
            "artist": "歌手",
            "tagging_by": "打轴人",
            "silence_ms": 500,
            "offset": 120,
            "custom": [
                "@Emoji=【A】,透明画像1x1.png,,Zoom=1,NoDecor",
                "@Emoji=【B】,透明画像1x1.png,,Zoom=1,NoDecor",
                "@Custom=通用装饰",
            ],
        },
    )
    settings.save()
    return page, project, (a, b)


class TestAxisGroupStandaloneExport:
    def test_multi_group_export_splits_files_with_suffix(self, qapp, tmp_path):
        page, project, (a, b) = _make_page(qapp, tmp_path)
        project.set_axis_groups(
            [
                AxisGroup(name="轴1", singer_ids=[a]),
                AxisGroup(name="轴2", singer_ids=[b]),
            ]
        )

        page._on_export()
        _drain_export(page, qapp)

        f1 = tmp_path / "song_轴1.lrc"
        f2 = tmp_path / "song_轴2.lrc"
        assert f1.is_file() and f2.is_file()
        assert not (tmp_path / "song.lrc").exists()

        text1 = f1.read_text(encoding="utf-8")
        text2 = f2.read_text(encoding="utf-8")
        # 内容按组过滤（字符间有时间戳，按单字断言）
        assert "あ" in text1 and "う" in text1 and "え" not in text1
        assert "え" in text2 and "お" in text2 and "あ" not in text2
        # @Emoji 按本组实际演唱者的触发词过滤
        assert "@Emoji=【A】" in text1 and "@Emoji=【B】" not in text1
        assert "@Emoji=【B】" in text2 and "@Emoji=【A】" not in text2
        # 主分组（轴1）携带完整标签信息；非主分组只留 @Emoji + 计时字段
        assert "@Title=曲名" in text1 and "@Artist=歌手" in text1
        assert "@TaggingBy=打轴人" in text1 and "@Custom=通用装饰" in text1
        assert "@Title" not in text2 and "@Artist" not in text2
        assert "@TaggingBy" not in text2 and "@Custom=通用装饰" not in text2
        # 计时字段两组都保留（缺了会破坏时间轴）
        assert "@SilencemSec=500" in text1 and "@SilencemSec=500" in text2
        assert "@Offset=+120" in text1 and "@Offset=+120" in text2

    def test_single_group_export_keeps_filename(self, qapp, tmp_path):
        page, project, (a, b) = _make_page(qapp, tmp_path)
        project.set_axis_groups([AxisGroup(name="轴1", singer_ids=[a])])

        page._on_export()
        _drain_export(page, qapp)

        f1 = tmp_path / "song.lrc"
        assert f1.is_file()
        assert not (tmp_path / "song_轴1.lrc").exists()
        text = f1.read_text(encoding="utf-8")
        # 单组：按该组过滤 + 完整标签（该组即主分组）
        assert "あ" in text and "え" not in text
        assert "@Title=曲名" in text

    def test_no_groups_exports_single_file_unfiltered(self, qapp, tmp_path):
        page, project, _ids = _make_page(qapp, tmp_path)

        page._on_export()
        _drain_export(page, qapp)

        f = tmp_path / "song.lrc"
        assert f.is_file()
        text = f.read_text(encoding="utf-8")
        assert "あ" in text and "え" in text

    def test_overwrite_prompt_merged_into_one_dialog(self, qapp, tmp_path, monkeypatch):
        """多个目标文件已存在时覆盖确认只弹一次，确认后全部覆盖。"""
        import strange_uta_game.frontend.export.export_interface as ei_mod

        page, project, (a, b) = _make_page(qapp, tmp_path)
        project.set_axis_groups(
            [
                AxisGroup(name="轴1", singer_ids=[a]),
                AxisGroup(name="轴2", singer_ids=[b]),
            ]
        )
        # 预置两个同名目标文件
        for name in ("song_轴1.lrc", "song_轴2.lrc"):
            (tmp_path / name).write_text("OLD", encoding="utf-8")

        prompts = []
        monkeypatch.setattr(
            ei_mod,
            "message_question",
            lambda *args, **kwargs: prompts.append(args) or True,
        )

        page._on_export()
        _drain_export(page, qapp)

        assert len(prompts) == 1, "覆盖确认应合并为一次弹出"
        # 两个文件名都在同一次提示里
        listed = prompts[0][2]
        assert "song_轴1.lrc" in listed and "song_轴2.lrc" in listed
        # 确认覆盖 → 两个文件都被重写
        assert (tmp_path / "song_轴1.lrc").read_text(encoding="utf-8") != "OLD"
        assert (tmp_path / "song_轴2.lrc").read_text(encoding="utf-8") != "OLD"

    def test_overwrite_prompt_cancel_aborts_export(self, qapp, tmp_path, monkeypatch):
        """合并提示中取消 → 整体中止，已有文件保持原样。"""
        import strange_uta_game.frontend.export.export_interface as ei_mod

        page, project, (a, b) = _make_page(qapp, tmp_path)
        project.set_axis_groups(
            [
                AxisGroup(name="轴1", singer_ids=[a]),
                AxisGroup(name="轴2", singer_ids=[b]),
            ]
        )
        for name in ("song_轴1.lrc", "song_轴2.lrc"):
            (tmp_path / name).write_text("OLD", encoding="utf-8")

        prompts = []
        monkeypatch.setattr(
            ei_mod,
            "message_question",
            lambda *args, **kwargs: prompts.append(args) or False,
        )

        page._on_export()
        _drain_export(page, qapp)

        assert len(prompts) == 1
        assert (tmp_path / "song_轴1.lrc").read_text(encoding="utf-8") == "OLD"
        assert (tmp_path / "song_轴2.lrc").read_text(encoding="utf-8") == "OLD"

    def test_empty_group_exports_all_singers(self, qapp, tmp_path):
        """组内不勾选任何演唱者 = 该轴包含全部演唱者。"""
        page, project, (a, b) = _make_page(qapp, tmp_path)
        project.set_axis_groups(
            [
                AxisGroup(name="轴1", singer_ids=[]),  # 空 = 全部（主分组）
                AxisGroup(name="轴2", singer_ids=[b]),
            ]
        )

        page._on_export()
        _drain_export(page, qapp)

        f1 = tmp_path / "song_轴1.lrc"
        f2 = tmp_path / "song_轴2.lrc"
        assert f1.is_file() and f2.is_file()
        text1 = f1.read_text(encoding="utf-8")
        # 全部演唱者的内容都在，@Emoji 两位都保留，且带完整标签（主分组）
        assert "あ" in text1 and "え" in text1
        assert "@Emoji=【A】" in text1 and "@Emoji=【B】" in text1
        assert "@Title=曲名" in text1 and "@Custom=通用装饰" in text1

    @pytest.mark.parametrize(
        "exporter", get_all_exporters(), ids=lambda exporter: type(exporter).__name__
    )
    def test_every_format_splits_lines_and_mixed_singers(self, qapp, tmp_path, exporter):
        """每个注册格式都要实际落盘，按行与按字指定的演唱者均生效。"""
        page, project, (a, b) = _make_page(qapp, tmp_path)
        duet = _timed_sentence("春夏秋", a)
        duet.characters[1].singer_id = b
        project.add_sentence(duet)
        project.set_axis_groups(
            [
                AxisGroup(name="轴1", singer_ids=[a]),
                AxisGroup(name="轴2", singer_ids=[b]),
            ]
        )
        _select_format(page, exporter.name)

        page._on_export()
        _drain_export(page, qapp)

        files = sorted(tmp_path.glob("song*"))
        assert [p.name for p in files] == [
            "song_轴1" + exporter.file_extension, "song_轴2" + exporter.file_extension
        ]
        first, second = (p.read_text(encoding="utf-8-sig") for p in files)
        for char in "あいう春秋":
            assert char in first and char not in second
        for char in "えお夏":
            assert char in second and char not in first
        assert project.sentences[-1].text == "春夏秋"
        page.deleteLater()

    @pytest.mark.parametrize("select_all", [False, True])
    def test_single_group_keeps_filename_and_filters_srt(self, qapp, tmp_path, select_all):
        page, project, (_, b) = _make_page(qapp, tmp_path)
        project.set_axis_groups([AxisGroup("独唱", [] if select_all else [b])])
        _select_format(page, "SRT")
        page._on_export()
        _drain_export(page, qapp)

        target = tmp_path / "song.srt"
        assert list(tmp_path.iterdir()) == [target]
        text = target.read_text(encoding="utf-8-sig")
        assert "えお" in text and ("あいう" in text) == select_all
        page.deleteLater()

    def test_group_with_tmp_suffix_keeps_both_outputs(self, qapp, tmp_path):
        page, project, (a, b) = _make_page(qapp, tmp_path)
        project.set_axis_groups([AxisGroup("主唱.tmp", [a]), AxisGroup("主唱", [b])])
        _select_format(page, "TXT")
        page._on_export()
        _drain_export(page, qapp)

        assert "あいう" in (tmp_path / "song_主唱.tmp.txt").read_text(encoding="utf-8")
        assert "えお" in (tmp_path / "song_主唱.txt").read_text(encoding="utf-8")
        page.deleteLater()

    def test_duplicate_sanitized_group_filenames_abort_export(self, qapp, tmp_path):
        """不同分组名 sanitize 后撞名 → 导出前中止，不写任何文件（H10）。"""
        page, project, (a, b) = _make_page(qapp, tmp_path)
        project.set_axis_groups(
            [
                AxisGroup(name="A/B", singer_ids=[a]),  # sanitize → A_B
                AxisGroup(name="A_B", singer_ids=[b]),  # 撞名
            ]
        )

        page._on_export()
        _drain_export(page, qapp)

        assert page._exporting is False
        assert list(tmp_path.glob("*.lrc")) == [], "撞名应整体中止，不落任何文件"

    def test_failed_job_cleans_tmp_and_rest_continue(self, qapp, tmp_path, monkeypatch):
        """单任务失败：.tmp 被清理、正式目标不残留，其余任务继续（H3）。"""
        from strange_uta_game.backend.application.export_service import ExportResult

        page, project, (a, b) = _make_page(qapp, tmp_path)
        project.set_axis_groups(
            [
                AxisGroup(name="轴1", singer_ids=[a]),
                AxisGroup(name="轴2", singer_ids=[b]),
            ]
        )

        service = page._export_service
        real_export = service.export
        state = {"n": 0}

        def fake_export(project_, format_name, file_path, **kwargs):
            state["n"] += 1
            if state["n"] == 1:
                # 模拟导出器写一半后失败：留下 .tmp 且不产生正式文件
                with open(file_path, "w", encoding="utf-8") as f:
                    f.write("PARTIAL")
                return ExportResult(success=False, error_message="boom")
            return real_export(project_, format_name, file_path, **kwargs)

        monkeypatch.setattr(service, "export", fake_export)

        page._on_export()
        _drain_export(page, qapp)

        assert not (tmp_path / "song_轴1.lrc").exists()
        assert not list(tmp_path.glob(".sug-export-*")), "失败后临时文件应被清理"
        assert (tmp_path / "song_轴2.lrc").is_file(), "其余任务应继续完成"
        assert page._exporting is False

    def test_emoji_trigger_matching_supports_bare_name(self, qapp):
        """触发词按【名】或裸名匹配（手写 custom 行可能不带括号）。"""
        _page, project, (a, _b) = _make_page(qapp, Path("X:/nonexistent-tmp"))
        group = AxisGroup(name="轴1", singer_ids=[a])

        # 带括号触发词：本组演唱者 A 的行保留
        data = build_axis_tag_data(project, group, is_primary=False)
        assert data["custom"] == ["@Emoji=【A】,透明画像1x1.png,,Zoom=1,NoDecor"]

        # 裸名触发词同样匹配
        settings = AppSettings()
        tags = settings.get("nicokara_tags")
        tags["custom"] = [
            "@Emoji=A,透明画像1x1.png,,Zoom=1",
            "@Emoji=B,透明画像1x1.png,,Zoom=1",
        ]
        settings.save()
        data = build_axis_tag_data(project, group, is_primary=False)
        assert data["custom"] == ["@Emoji=A,透明画像1x1.png,,Zoom=1"]


def _select_format(page, name: str) -> None:
    for i in range(page.format_list.count()):
        item = page.format_list.item(i)
        if item.data(Qt.ItemDataRole.UserRole) == name:
            page.format_list.setCurrentRow(i)
            return
    pytest.fail(f"找不到格式 {name}")


@pytest.mark.parametrize("embedded", [False, True])
def test_group_editor_and_summary_shared_by_all_formats(qtbot, monkeypatch, embedded):
    from strange_uta_game.frontend.export.axis_group_dialog import AxisGroupDialog

    page = ExportInterface(embedded=embedded)
    qtbot.addWidget(page)
    project = Project(singers=[Singer(name="A", is_default=True), Singer(name="B")])
    a, b = (s.id for s in project.singers)
    project.add_sentence(_timed_sentence("甲", a))
    project.add_sentence(_timed_sentence("乙", b))
    page.set_project(project)
    _select_format(page, "SRT")
    page.resize(1050, 740)
    page.show()
    assert page._btn_axis_groups.isVisible()
    assert not page._btn_clear_groups.isVisible()

    def edit(dialog):
        dialog._cards[0].edit_name.setText("独唱")
        dialog._cards[0].checkboxes[1].setChecked(True)
        dialog._on_accept()
        return dialog.result()

    monkeypatch.setattr(AxisGroupDialog, "exec", edit)
    page._btn_axis_groups.click()
    assert project.axis_groups == [AxisGroup("独唱", [b], is_primary=True)]
    for exporter in get_all_exporters():
        _select_format(page, exporter.name)
        assert page._singer_group.isVisible()
        assert page._btn_axis_groups.isVisible()
        assert page._btn_clear_groups.isVisible()
        assert "独唱（B）" in page._axis_summary_label.text()
        is_nico = exporter.name.startswith("Nicokara")
        is_kira = exporter.name == "Kirakara"
        assert page._chk_insert_singer_tags.isVisible() == (is_nico or is_kira)
        assert page._chk_insert_singer_each_line.isVisible() == (is_nico or is_kira)
        assert page._btn_emoji_config.isVisible() == is_nico
        assert page.btn_tags.isVisible() == is_nico
        assert page._romaji_option_row.isVisible() == is_kira
        assert page._pagination_option_row.isVisible() == is_kira

    page.set_project(Project())
    assert page._axis_summary_label.text().startswith("未分组")
    assert not page._btn_clear_groups.isVisible()


def test_clear_groups_restores_unfiltered_export(qapp, tmp_path, monkeypatch):
    from strange_uta_game.frontend.export import export_interface

    page, project, (a, b) = _make_page(qapp, tmp_path)
    dirty = []
    page._store = SimpleNamespace(mark_dirty=lambda: dirty.append(True))
    project.set_axis_groups([AxisGroup("主", [a]), AxisGroup("副", [b])])
    _select_format(page, "TXT")
    answers = iter([False, True])
    monkeypatch.setattr(export_interface, "message_question", lambda *args, **kw: next(answers))
    page._btn_clear_groups.click()
    assert len(project.axis_groups) == 2 and not dirty
    page._btn_clear_groups.click()
    assert not project.axis_groups and dirty == [True]
    assert page._btn_clear_groups.isHidden()
    assert "未分组" in page._axis_summary_label.text()
    page._on_export()
    _drain_export(page, qapp)
    result = (tmp_path / "song.txt").read_text(encoding="utf-8")
    assert "あいう" in result and "えお" in result
    page.deleteLater()


def test_export_preflight_only_repairs_selected_singers(qapp, tmp_path, monkeypatch):
    from strange_uta_game.frontend.export import export_interface

    page, project, (a, b) = _make_page(qapp, tmp_path)
    project.set_axis_groups([AxisGroup("副歌", [b])])
    _select_format(page, "TXT")
    first, second = project.sentences[0].characters[:2]
    second.singer_id = b
    first.needs_guide = True
    for char in [first, second]:
        char.ruby = Ruby(parts=[RubyPart(text="ふ"), RubyPart(text="り")])

    def split(dialog):
        preview = dialog._preview.toPlainText()
        assert "い" in preview and "あ" not in preview
        dialog.btn_char.click()
        return dialog.result()

    monkeypatch.setattr(export_interface.RubyMismatchDialog, "exec", split)
    monkeypatch.setattr(
        export_interface, "message_question",
        lambda *a, **kw: pytest.fail("组外的导唱待办不应触发提示"),
    )
    page._on_export()
    _drain_export(page, qapp)
    assert (tmp_path / "song.txt").is_file()
    assert [p.text for p in first.ruby.parts] == ["ふ", "り"]
    assert [p.text for p in second.ruby.parts] == ["ふり"]
    page.deleteLater()


@pytest.mark.parametrize("cancel", [False, True])
def test_quick_export_uses_actual_group_paths(qtbot, tmp_path, monkeypatch, cancel):
    from strange_uta_game.frontend.editor.timing_interface import EditorInterface
    from strange_uta_game.frontend.export import export_interface

    editor = QWidget()
    qtbot.addWidget(editor)
    editor._project = Project(singers=[Singer(name="A"), Singer(name="B")])
    a, b = (s.id for s in editor._project.singers)
    editor._project.add_sentence(_timed_sentence("甲", a))
    editor._project.add_sentence(_timed_sentence("乙", b))
    editor._project.set_axis_groups([AxisGroup("主", [a]), AxisGroup("副", [b])])
    editor._prompt_if_needs_guide_pending = lambda: True
    editor._file_loader = SimpleNamespace(_notify_main_window_frameless_refresh=lambda: None)
    AppSettings().set("export.default_format", "SRT")
    AppSettings().save()
    base = tmp_path / "song.v2.srt"
    first, second = tmp_path / "song.v2_主.srt", tmp_path / "song.v2_副.srt"
    for path in (base, first, second):
        path.write_text("OLD", encoding="utf-8")

    def save_as(*args, **kwargs):
        assert kwargs["options"] & QFileDialog.Option.DontConfirmOverwrite
        return str(base), ""

    prompts = []
    monkeypatch.setattr(QFileDialog, "getSaveFileName", save_as)
    monkeypatch.setattr(
        export_interface, "message_question",
        lambda *args, **kwargs: prompts.append(args[2]) or not cancel,
    )
    EditorInterface._on_quick_export(editor)
    qtbot.waitUntil(lambda: not getattr(editor, "_quick_export_running", False))
    assert len(prompts) == 1
    assert first.name in prompts[0] and second.name in prompts[0]
    assert base.name not in prompts[0] and base.read_text(encoding="utf-8") == "OLD"
    text1, text2 = (p.read_text(encoding="utf-8") for p in (first, second))
    if cancel:
        assert text1 == text2 == "OLD"
    else:
        assert "甲" in text1 and "乙" not in text1
        assert "乙" in text2 and "甲" not in text2
        assert AppSettings().get("export.last_export_dir") == str(tmp_path)


class TestTtmlAxisGroupExport:
    def test_ttml_multi_group_export_splits_files(self, qapp, tmp_path):
        page, project, (a, b) = _make_page(qapp, tmp_path)
        _select_format(page, "TTML")
        project.set_axis_groups(
            [
                AxisGroup(name="轴1", singer_ids=[a]),
                AxisGroup(name="轴2", singer_ids=[b]),
            ]
        )

        page._on_export()
        _drain_export(page, qapp)

        f1 = tmp_path / "song_轴1.ttml"
        f2 = tmp_path / "song_轴2.ttml"
        assert f1.is_file() and f2.is_file()
        doc1 = TTMLParser().parse_document(f1.read_text(encoding="utf-8"))
        doc2 = TTMLParser().parse_document(f2.read_text(encoding="utf-8"))
        assert "".join(line.text for line in doc1.lines) == "あいう"
        assert "".join(line.text for line in doc2.lines) == "えお"
        assert {agent.name for agent in doc1.agents.values()} == {"A"}
        assert {agent.name for agent in doc2.agents.values()} == {"B"}

    def test_ttml_axis_groups_decide_aux_merge(
        self, qapp, tmp_path, monkeypatch
    ):
        import strange_uta_game.frontend.export.export_interface as ei_mod

        # 三次导出写同一目标文件；覆盖确认统一返回 True，避免模态框挂住。
        monkeypatch.setattr(
            ei_mod, "message_question", lambda *args, **kwargs: True
        )
        page, project, (a, _b) = _make_page(qapp, tmp_path)
        _select_format(page, "TTML")
        translator = Singer(
            name="翻译", color="#45B7D1", ttml_role="x-translation"
        )
        project.add_singer(translator)
        parent = project.sentences[0]
        parent.song_part = "Verse"
        aux = Sentence.from_text("翻译", translator.id)
        aux.aux_role = "x-translation"
        aux.aux_parent_id = parent.id
        aux.aux_lang = "zh-CN"
        project.sentences.insert(1, aux)

        # 轴分组只含主唱：副轴不进入文件。
        project.set_axis_groups([AxisGroup(name="主唱", singer_ids=[a])])
        page._on_export()
        _drain_export(page, qapp)
        text = (tmp_path / "song.ttml").read_text(encoding="utf-8")
        assert 'ttm:role="x-translation"' not in text
        assert "翻译" not in text
        assert 'song-part="Verse"' in text

        # 主唱 + 翻译同组：翻译合并回主行的 x-translation span。
        project.set_axis_groups(
            [AxisGroup(name="主唱", singer_ids=[a, translator.id])]
        )
        page._on_export()
        _drain_export(page, qapp)
        text = (tmp_path / "song.ttml").read_text(encoding="utf-8")
        assert 'ttm:role="x-translation"' in text
        assert "翻译" in text

        # 只选翻译：父行不在组内，翻译单独成 p（仍保留 x-translation）。
        project.set_axis_groups(
            [AxisGroup(name="翻译", singer_ids=[translator.id])]
        )
        page._on_export()
        _drain_export(page, qapp)
        text = (tmp_path / "song.ttml").read_text(encoding="utf-8")
        assert 'ttm:role="x-translation"' in text
        assert "あいう" not in text
