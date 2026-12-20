"""行详情保存：字符级标志回填 + 演唱者名危险字符检测。

覆盖 H2 / H13：
- 保存按 6 列重建 Character，表格承载不了的 force_singer_tag / needs_guide /
  is_guide 在结构未变（字符数一致）时按原位置回填（H2）；
- 增删字符导致无法对齐时丢弃标志并提示，且仅在原字符确实带标志时提示（H2）；
- 演唱者名含逗号（列分隔符）时保存中止、提示改名，不重建字符（H13）。
"""

from __future__ import annotations

import pytest
from PyQt6.QtCore import QEvent

from strange_uta_game.backend.domain import Character, Project, Ruby, Sentence, Singer
from strange_uta_game.backend.domain.models import RubyPart
from strange_uta_game.frontend.editor import line_detail_dialog
from strange_uta_game.frontend.editor.line_detail_dialog import LineDetailDialog


class _InfoBarRecorder:
    """记录行详情对话框内 InfoBar 调用（避免 offscreen 弹气泡）。"""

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


@pytest.fixture(autouse=True)
def _dialog_environment(qapp, monkeypatch):
    _InfoBarRecorder.calls.clear()
    monkeypatch.setattr(line_detail_dialog, "InfoBar", _InfoBarRecorder)
    yield
    # 在后续语言切换测试刷新全局样式前，处理 Qt 排队的控件销毁事件。
    qapp.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def _make_project() -> tuple[Project, Singer, Singer]:
    project = Project(
        singers=[
            Singer(name="A", color="#FF0000", is_default=True),
            Singer(name="B", color="#00FF00"),
        ]
    )
    return project, project.singers[0], project.singers[1]


def _linked_chars(a: Singer, b: Singer) -> list[Character]:
    # 前两字连词 → 表格为单行 "あいう"，便于整行编辑
    c0 = Character(
        char="あ", check_count=1, timestamps=[1000],
        linked_to_next=True, singer_id=a.id, needs_guide=True,
    )
    c1 = Character(
        char="い", check_count=1, timestamps=[2000],
        linked_to_next=True, singer_id=a.id, force_singer_tag=True,
    )
    c2 = Character(char="う", check_count=1, timestamps=[3000], singer_id=b.id, is_guide=True)
    return [c0, c1, c2]


def test_flags_restored_when_structure_unchanged():
    """结构未变：保存重建后三个字符级标志按原位置保留。"""
    project, a, b = _make_project()
    sentence = Sentence(singer_id=a.id, characters=_linked_chars(a, b))
    dialog = LineDetailDialog(sentence, project=project)

    dialog._on_save()

    assert [c.char for c in sentence.characters] == ["あ", "い", "う"]
    assert sentence.characters[0].needs_guide is True
    assert sentence.characters[1].force_singer_tag is True
    assert sentence.characters[2].is_guide is True
    # 正常保存不应触发 warning/error
    kinds = [kind for kind, _kw in _InfoBarRecorder.calls]
    assert "warning" not in kinds and "error" not in kinds


def test_flags_dropped_and_warned_when_structure_changed():
    """增删字符无法按位对齐：标志丢弃并给出提示。"""
    project, a, b = _make_project()
    sentence = Sentence(singer_id=a.id, characters=_linked_chars(a, b))
    dialog = LineDetailDialog(sentence, project=project)

    # 单行 3 字 → 4 字：字符列加一字，节奏点列加一项
    dialog.table.item(0, 0).setText("あいうえ")
    dialog.table.item(0, 2).setText("1,1,1,1")
    dialog._on_save()

    assert len(sentence.characters) == 4
    assert all(not c.needs_guide for c in sentence.characters)
    assert all(not c.force_singer_tag for c in sentence.characters)
    assert all(not c.is_guide for c in sentence.characters)
    warnings = [kw for kind, kw in _InfoBarRecorder.calls if kind == "warning"]
    assert warnings and "标志" in warnings[0]["title"]


def test_no_flag_warning_when_no_flags_present():
    """原字符不带任何标志时，结构变化不应误报「标志已丢弃」。"""
    project, a, b = _make_project()
    plain = [
        Character(char="あ", check_count=1, timestamps=[1000],
                  linked_to_next=True, singer_id=a.id),
        Character(char="い", check_count=1, timestamps=[2000],
                  linked_to_next=True, singer_id=a.id),
        Character(char="う", check_count=1, timestamps=[3000], singer_id=b.id),
    ]
    sentence = Sentence(singer_id=a.id, characters=plain)
    dialog = LineDetailDialog(sentence, project=project)

    dialog.table.item(0, 0).setText("あいうえ")
    dialog.table.item(0, 2).setText("1,1,1,1")
    dialog._on_save()

    assert len(sentence.characters) == 4
    warnings = [kw for kind, kw in _InfoBarRecorder.calls if kind == "warning"]
    assert warnings == []


def test_comma_singer_name_aborts_save():
    """演唱者名含逗号：保存中止并提示改名，字符不被重建。"""
    project = Project(singers=[Singer(name="A,B", color="#FF0000", is_default=True)])
    s = project.singers[0]
    sentence = Sentence(
        singer_id=s.id,
        characters=[
            Character(char="あ", check_count=1, timestamps=[1000], singer_id=s.id),
        ],
    )
    dialog = LineDetailDialog(sentence, project=project)

    original_chars = sentence.characters
    dialog.edit_song_part.setText("Chorus")
    dialog._on_save()

    errors = [kw for kind, kw in _InfoBarRecorder.calls if kind == "error"]
    assert errors and "逗号" in errors[0]["title"]
    # 未重建字符、未标记已修改、段落也未被部分写入
    assert sentence.characters is original_chars
    assert sentence.song_part == ""
    assert dialog.was_modified() is False


def test_song_part_edits_sentence():
    project, singer, _other = _make_project()
    sentence = Sentence.from_text("あ", singer.id)
    dialog = LineDetailDialog(sentence, project=project)
    dialog.edit_song_part.setText("Chorus")
    dialog._on_save()
    assert sentence.song_part == "Chorus"
    dialog.deleteLater()


@pytest.mark.parametrize("invalid", [False, True])
def test_cancel_or_invalid_input_does_not_commit_draft(invalid):
    project, a, b = _make_project()
    sentence = Sentence(singer_id=a.id, characters=_linked_chars(a, b))
    saved = sentence.characters
    dialog = LineDetailDialog(sentence, project=project)
    dialog._on_save()
    assert not dialog.was_modified()

    dialog.table.item(0, 0).setText("かきく")
    dialog.edit_song_part.setText("Bridge")
    dialog._add_character()
    assert dialog.table.item(0, 0).text() == "かきく"
    assert dialog.table.rowCount() == 2
    if invalid:
        dialog.table.item(1, 2).setText("bad")
        dialog._on_save()
        dialog._add_character()
        assert dialog.table.rowCount() == 2
        assert dialog.table.item(1, 2).text() == "bad"
    dialog.reject()
    assert sentence.characters is saved
    assert sentence.text == "あいう"
    assert sentence.song_part == ""
    assert not dialog.was_modified()


def test_copy_paste_and_delete_keep_pending_edits_and_last_save():
    project, a, b = _make_project()
    sentence = Sentence(singer_id=a.id, characters=_linked_chars(a, b))
    for ch in sentence.characters:
        ch.set_offset(57)
    dialog = LineDetailDialog(sentence, project=project)
    dialog.table.selectRow(0)
    dialog.table.item(0, 0).setText("かきく")
    dialog._copy_characters()
    dialog.table.item(0, 0).setText("さしす")
    dialog._insert_characters()
    assert dialog.table.item(0, 0).text() == "さしす"
    assert dialog.table.item(1, 0).text() == "かきく"
    dialog.table.selectRow(0)
    dialog.table.item(1, 0).setText("なにぬ")
    dialog._delete_characters()
    assert sentence.text == "あいう"
    assert not dialog.was_modified()
    dialog._on_save()
    assert dialog.was_modified()
    assert sentence.text == "なにぬ"
    assert sentence.characters[0].needs_guide
    assert sentence.characters[1].force_singer_tag
    assert sentence.characters[2].is_guide
    assert sentence.characters[0].global_timestamps == [1057]
    dialog._add_character()
    dialog.table.item(0, 4).setText("bad")
    dialog._on_save()
    dialog.reject()
    assert sentence.text == "なにぬ"
    assert dialog.was_modified()


def test_edit_preserves_raw_ms_clipped_offset_and_non_table_fields():
    project, a, b = _make_project()
    first = Character(
        char="歌", check_count=2, timestamps=[12, 1234], singer_id=a.id,
        linked_to_next=True, is_rest=True, is_guide=True,
    )
    first.set_ruby(Ruby(parts=[RubyPart("う"), RubyPart("た")]))
    last = Character(
        char="。", check_count=0, is_sentence_end=True, sentence_end_ts=1567,
        is_line_end=True, singer_id=a.id, needs_guide=True,
    )
    for ch in (first, last):
        ch.set_offset(-33)
    sentence = Sentence(singer_id=a.id, characters=[first, last])
    dialog = LineDetailDialog(sentence, project=project)
    assert dialog.table.item(0, 4).text() == "00:00.00,00:01.201,00:01.534"
    dialog.table.item(0, 5).setText("B,A")
    dialog._on_save()
    saved, end = sentence.characters
    assert saved.singer_id == b.id
    assert saved.timestamps == [12, 1234]
    assert saved.global_timestamps == [0, 1201]
    assert saved.check_count == 2 and end.check_count == 0
    assert saved.is_rest and saved.is_guide and saved.linked_to_next
    assert end.needs_guide and end.sentence_end_ts == 1567
    assert saved.ruby.text == "うた" and saved.ruby.singer_id == b.id
    dialog.table.item(0, 4).setText("00:00.00,00:01.29,00:01.678")
    dialog._on_save()
    saved, end = sentence.characters
    assert saved.timestamps == [12, 1323]
    assert end.sentence_end_ts == 1711
    assert saved.ruby.timestamps == saved.timestamps
    dialog.table.item(0, 3).setText("")
    dialog._on_save()
    assert sentence.characters[-1].sentence_end_ts is None
    assert sentence.characters[0].timestamps == [12, 1323]


def test_changing_checkpoint_count_keeps_release_separate():
    ch = Character(
        char="歌", singer_id="a", timestamps=[2739], check_count=1,
        is_sentence_end=True, sentence_end_ts=10064, is_line_end=True,
    )
    sentence = Sentence(singer_id="a", characters=[ch])
    dialog = LineDetailDialog(sentence)
    dialog.table.item(0, 2).setText("2")
    dialog._on_save()
    saved = sentence.characters[0]
    assert saved.singer_id == "a"
    assert saved.check_count == 2 and saved.timestamps == [2739]
    assert saved.sentence_end_ts == 10064
    assert dialog.table.item(0, 4).text() == "00:02.739,,00:10.064"


@pytest.mark.parametrize("target", ["same", "new_project", "new_lyrics"])
def test_timing_editor_saves_line_without_other_pages(qtbot, monkeypatch, target):
    """单独创建打轴界面即可打开行详情、保存修改并通知项目。"""
    from strange_uta_game.frontend.editor import EditorInterface
    from strange_uta_game.frontend.project_store import ProjectStore

    def edit_line(dialog):
        dialog.edit_song_part.setText("Verse")
        if target == "new_project":
            store.load_project(Project())
        elif target == "new_lyrics":
            project.sentences = [Sentence.from_text("新歌词", singer.id)]
        dialog._on_save()
        return 0

    monkeypatch.setattr(LineDetailDialog, "exec", edit_line)
    monkeypatch.setattr(EditorInterface, "_init_keysound", lambda self: None)
    editor = EditorInterface()
    qtbot.addWidget(editor)
    store = ProjectStore(editor)
    editor.set_store(store)
    project, singer, _other = _make_project()
    project.add_sentence(Sentence.from_text("歌", singer.id))
    store.load_project(project)
    assert not store.dirty

    editor._on_modify_line()

    if target == "same":
        assert project.sentences[0].song_part == "Verse"
        assert store.dirty
    else:
        assert not store.dirty
        if target == "new_project":
            assert not store.project.sentences
        else:
            assert project.sentences[0].text == "新歌词"
            assert not project.sentences[0].song_part
