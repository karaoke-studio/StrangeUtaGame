from __future__ import annotations

from copy import deepcopy
from types import MethodType, SimpleNamespace
from unittest.mock import MagicMock

import pytest
from PyQt6.QtCore import QMimeData, QPoint, Qt
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication

from strange_uta_game.backend.application import CommandManager, TimingService
from strange_uta_game.backend.domain import Character, Project, Ruby, RubyPart, Sentence, Singer
from strange_uta_game.frontend.editor import timing_interface as timing_module
from strange_uta_game.frontend.editor.timing_interface import EditorInterface


class _Clipboard:
    def __init__(self, mime: QMimeData | None = None) -> None:
        self.mime = mime or QMimeData()

    def text(self) -> str:
        return self.mime.text()

    def mimeData(self) -> QMimeData:  # noqa: N801 - mirror QClipboard API
        return self.mime

    def setMimeData(self, mime: QMimeData) -> None:  # noqa: N801
        self.mime = mime

    def setText(self, text: str) -> None:  # noqa: N801 - 整体替换（含清除富 MIME）
        mime = QMimeData()
        mime.setText(text)
        self.mime = mime


def test_copy_uses_inline_text_and_private_inline_payload(monkeypatch) -> None:
    clipboard = _Clipboard()
    monkeypatch.setattr(
        QApplication, "clipboard", staticmethod(lambda: clipboard)
    )
    monkeypatch.setattr(timing_module.InfoBar, "success", lambda **_kwargs: None)

    character = Character(char="字", timestamps=[1230], singer_id="singer")
    sentence = Sentence(singer_id="singer", characters=[character])
    preview = SimpleNamespace(
        get_selected_char_ranges=lambda: [(0, 0, 0)],
        is_extended_selection=lambda: False,
    )
    editor = _bind_copy_helpers(
        SimpleNamespace(
            _project=SimpleNamespace(
                singers=[], sentences=[sentence], global_offset_ms=0
            ),
            preview=preview,
            _current_line_idx=0,
            tr=lambda text: text,
        )
    )

    EditorInterface._on_copy_chars(editor)

    assert clipboard.text() == "[00:01.23]字"
    assert clipboard.mimeData().hasFormat(
        timing_module._SUG_INLINE_CLIPBOARD_MIME
    )
    payload = bytes(
        clipboard.mimeData().data(timing_module._SUG_INLINE_CLIPBOARD_MIME)
    ).decode("utf-8")
    assert payload == "[00:01.23]字"


def test_paste_ttml_into_existing_project_does_not_insert_xml(monkeypatch) -> None:
    mime = QMimeData()
    mime.setText(
        '<tt xmlns="http://www.w3.org/ns/ttml"><body>'
        '<p begin="1.000" end="2.000">歌</p></body></tt>'
    )
    clipboard = _Clipboard(mime)
    monkeypatch.setattr(
        QApplication, "clipboard", staticmethod(lambda: clipboard)
    )
    warnings: list[dict] = []
    monkeypatch.setattr(
        timing_module.InfoBar, "warning", lambda **kwargs: warnings.append(kwargs)
    )

    inserted: list[str] = []
    loaded: list[str] = []
    editor = SimpleNamespace(
        _copied_chars=None,
        _INLINE_TS_DETECT_RE=timing_module.EditorInterface._INLINE_TS_DETECT_RE,
        _file_loader=SimpleNamespace(
            can_load_from_clipboard=lambda: False,
            load_lyrics_from_text=lambda text: loaded.append(text),
        ),
        _paste_chars_at_cursor=lambda text: inserted.append(text),
        tr=lambda text: text,
    )

    EditorInterface._on_paste_lyrics(editor)

    assert inserted == []
    assert loaded == []
    assert warnings and "TTML" in warnings[0]["title"]


def test_paste_prefers_private_inline_payload_over_plain_text(monkeypatch) -> None:
    mime = QMimeData()
    mime.setText("[00:01.23]字")
    mime.setData(
        timing_module._SUG_INLINE_CLIPBOARD_MIME,
        "[00:01.23]字".encode(),
    )
    clipboard = _Clipboard(mime)
    monkeypatch.setattr(
        QApplication, "clipboard", staticmethod(lambda: clipboard)
    )

    pasted: list[str] = []
    editor = SimpleNamespace(
        _copied_chars=None,
        _paste_inline_format=lambda text, **kwargs: pasted.append(text),
        _file_loader=SimpleNamespace(can_load_from_clipboard=lambda: False),
        _paste_chars_at_cursor=lambda _text: None,
    )

    EditorInterface._on_paste_lyrics(editor)

    assert pasted == ["[00:01.23]字"]


# ── Ctrl+Shift+C 纯文本复制（正文，不含注音/节奏点/时间码） ──


def _bind_copy_helpers(editor):
    for name in ("_resolve_copy_ranges", "_copy_chars_to_clipboard"):
        setattr(editor, name, MethodType(getattr(EditorInterface, name), editor))
    return editor

def _plain_copy_editor(sentences, ranges):
    preview = SimpleNamespace(
        get_selected_char_ranges=lambda: ranges,
        is_extended_selection=lambda: False,
        _current_char_idx=0,
    )
    return _bind_copy_helpers(
        SimpleNamespace(
            _project=SimpleNamespace(
                singers=[], sentences=sentences, global_offset_ms=0
            ),
            preview=preview,
            _current_line_idx=0,
            tr=lambda text: text,
        )
    )


def test_copy_plain_text_current_char_strips_timestamp(monkeypatch) -> None:
    clipboard = _Clipboard()
    monkeypatch.setattr(
        QApplication, "clipboard", staticmethod(lambda: clipboard)
    )
    monkeypatch.setattr(timing_module.InfoBar, "success", lambda **_kwargs: None)

    character = Character(char="字", timestamps=[1230], check_count=1)
    sentence = Sentence(singer_id="singer", characters=[character])

    EditorInterface._on_copy_plain_text(
        _plain_copy_editor([sentence], ranges=[])
    )

    # 正文纯文本：不带时间码，与富复制的 "[00:01.23]字" 相对
    assert clipboard.text() == "字"
    assert not clipboard.mimeData().hasFormat(
        timing_module._SUG_INLINE_CLIPBOARD_MIME
    )


def test_copy_plain_text_single_line_selection(monkeypatch) -> None:
    clipboard = _Clipboard()
    monkeypatch.setattr(
        QApplication, "clipboard", staticmethod(lambda: clipboard)
    )
    monkeypatch.setattr(timing_module.InfoBar, "success", lambda **_kwargs: None)

    sentence = Sentence(
        singer_id="singer",
        characters=[
            Character(char="歌", timestamps=[100], check_count=1),
            Character(char="词", timestamps=[200], check_count=1),
            Character(char="内", timestamps=[300], check_count=1),
        ],
    )

    # 划选 [0, 1] 两个字符
    EditorInterface._on_copy_plain_text(
        _plain_copy_editor([sentence], ranges=[(0, 0, 1)])
    )

    assert clipboard.text() == "歌词"
    assert not clipboard.mimeData().hasFormat(
        timing_module._SUG_INLINE_CLIPBOARD_MIME
    )


def test_copy_plain_text_multi_line_selection_joins_newline(monkeypatch) -> None:
    clipboard = _Clipboard()
    monkeypatch.setattr(
        QApplication, "clipboard", staticmethod(lambda: clipboard)
    )
    monkeypatch.setattr(timing_module.InfoBar, "success", lambda **_kwargs: None)

    line1 = Sentence(
        singer_id="singer",
        characters=[
            Character(char="甲", timestamps=[100], check_count=1),
            Character(char="乙", timestamps=[200], check_count=1),
        ],
    )
    line2 = Sentence(
        singer_id="singer",
        characters=[
            Character(char="丙", timestamps=[300], check_count=1),
            Character(char="丁", timestamps=[400], check_count=1),
        ],
    )

    # 跨行划选：第 0 行 [0,1] 到第 1 行 [0,1]
    EditorInterface._on_copy_plain_text(
        _plain_copy_editor([line1, line2], ranges=[(0, 0, 1), (1, 0, 1)])
    )

    assert clipboard.text() == "甲乙\n丙丁"


def test_copy_plain_text_replaces_stale_rich_mime(monkeypatch) -> None:
    """纯文本复制整体替换剪贴板，先前富复制的自定义 MIME 一并清除。

    Ctrl+V 靠 hasFormat(SUG MIME) 识别富内容；若纯文本复制不清掉旧
    MIME，下一次粘贴会把旧富内容误当本次复制的内容还原。
    """
    rich = QMimeData()
    rich.setText("[00:01.23]旧")
    rich.setData(
        timing_module._SUG_INLINE_CLIPBOARD_MIME, "[00:01.23]旧".encode()
    )
    clipboard = _Clipboard(rich)
    monkeypatch.setattr(
        QApplication, "clipboard", staticmethod(lambda: clipboard)
    )
    monkeypatch.setattr(timing_module.InfoBar, "success", lambda **_kwargs: None)

    character = Character(char="新", timestamps=[500], check_count=1)
    sentence = Sentence(singer_id="singer", characters=[character])

    EditorInterface._on_copy_plain_text(
        _plain_copy_editor([sentence], ranges=[])
    )

    assert clipboard.text() == "新"
    assert not clipboard.mimeData().hasFormat(
        timing_module._SUG_INLINE_CLIPBOARD_MIME
    )


class _CopyKeyEvent:
    """剪贴板快捷键的按键事件替身。"""

    def __init__(self, *, shift: bool, key=Qt.Key.Key_C):
        self._key = key
        self._modifiers = Qt.KeyboardModifier.ControlModifier | (
            Qt.KeyboardModifier.ShiftModifier if shift
            else Qt.KeyboardModifier.NoModifier
        )
        self.accepted = False

    def key(self):
        return self._key

    def modifiers(self):
        return self._modifiers

    def nativeVirtualKey(self):
        return 0

    def nativeScanCode(self):
        return 0

    def isAutoRepeat(self):
        return False

    def accept(self):
        self.accepted = True


def test_ctrl_shift_c_dispatches_to_plain_copy() -> None:
    """硬编码分发：Ctrl+Shift+C → 纯文本复制，不落入 Ctrl+C 富复制。"""
    calls = []
    editor = SimpleNamespace(
        _timing_service=None,
        _on_copy_plain_text=lambda: calls.append("plain"),
        _on_copy_chars=lambda: calls.append("rich"),
    )

    event = _CopyKeyEvent(shift=True)
    EditorInterface._keyPressEvent_impl(editor, event)

    assert event.accepted is True
    assert calls == ["plain"]

    event = _CopyKeyEvent(shift=False)
    EditorInterface._keyPressEvent_impl(editor, event)

    assert event.accepted is True
    assert calls == ["plain", "rich"]

@pytest.fixture
def editor_clipboard(qapp, monkeypatch):
    clipboard = _Clipboard()
    monkeypatch.setattr(QApplication, "clipboard", staticmethod(lambda: clipboard))
    monkeypatch.setattr(timing_module.InfoBar, "success", lambda **_kwargs: None)
    project = Project()
    singer = project.get_default_singer().id
    project.sentences = [Sentence.from_text(line, singer) for line in ("ABC", "DEF", "GHI")]
    engine = MagicMock()
    engine.is_playing.return_value = False
    engine.get_position_ms.return_value = 0
    engine.get_display_position_ms.return_value = 0
    engine.get_duration_ms.return_value = 0
    service = TimingService(engine, CommandManager())
    service.set_project(project)
    editor = EditorInterface()
    editor.set_timing_service(service)
    editor.set_project(project)
    yield editor, project, clipboard
    editor.close()
    editor.deleteLater()
    qapp.processEvents()

def test_shift_arrows_can_cross_mouse_anchor_before_paste(editor_clipboard):
    editor, project, clipboard = editor_clipboard
    view = editor.preview
    view.resize(900, 500)
    view.grab()
    points = {c: r.center() for r, line, c in view._char_hitboxes if line == 0}
    shift = Qt.KeyboardModifier.ShiftModifier
    QTest.mouseClick(view, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, points[1])
    QTest.mouseClick(view, Qt.MouseButton.LeftButton, shift, points[0])
    assert view.get_selected_text() == "AB"

    # 终点从 A 越过起点 B 到达 C，粘贴只替换 BC。
    QTest.keyClick(editor, Qt.Key.Key_Right, shift)
    QTest.keyClick(editor, Qt.Key.Key_Right, shift)
    clipboard.setText("[T]星")
    editor._on_paste_lyrics()
    assert project.sentences[0].text == "A星"

def test_replace_across_lines_keeps_suffix_and_moves_cursor_before_it(editor_clipboard):
    editor, project, clipboard = editor_clipboard
    before = deepcopy(project.sentences)
    editor.preview.add_extended_selection_range(0, 1, 2, 1)
    clipboard.setText("[T]春\n[T]秋")
    editor._on_paste_lyrics()

    assert [row.text for row in project.sentences] == ["A春", "秋I"]
    assert not project.sentences[0].characters[0].is_sentence_end
    assert editor.preview.get_normalized_selection() == (1, 0, 1, 0)
    editor._on_undo()
    assert project.sentences == before
    editor._on_redo()
    assert [row.text for row in project.sentences] == ["A春", "秋I"]
    editor._on_paste_lyrics()
    assert [row.text for row in project.sentences] == ["A春", "秋春", "秋I"]

def test_paste_over_scattered_selection_only_removes_selected_chars(editor_clipboard):
    editor, project, clipboard = editor_clipboard
    for line, index in [(2, 1), (0, 2), (0, 0)]:
        editor.preview.toggle_extended_selection_char(line, index)
    editor._on_copy_chars()
    assert clipboard.text() == "[T]A[T]C[>T]\n[T]H"
    editor._on_copy_plain_text()
    assert clipboard.text() == "AC\nH"
    clipboard.setText("[T]星")
    editor._on_paste_lyrics()
    assert [row.text for row in project.sentences] == ["星B", "DEF", "GI"]
    assert editor.preview.get_selected_char_ranges() == [(0, 0, 0)]
    editor._on_undo()
    assert [row.text for row in project.sentences] == ["ABC", "DEF", "GHI"]

def test_copy_paste_in_place_preserves_millisecond_timestamps(editor_clipboard):
    editor, project, _ = editor_clipboard
    other = Singer(name="合唱")
    project.singers.append(other)
    first, middle, _ = project.sentences
    middle.characters.clear()
    ch = first.characters[1]
    ch.singer_id = other.id
    ch.check_count = 2
    ch.add_timestamp(1234)
    ch.add_timestamp(1567)
    ch.set_ruby(Ruby(parts=[RubyPart("え"), RubyPart("い")]))
    first.characters[-1].set_sentence_end_ts(1897)
    before = deepcopy(project.sentences)

    editor.preview.add_extended_selection_range(0, 1, 2, 0)
    editor._on_copy_chars()
    editor._on_paste_lyrics()

    assert project.sentences == before
    assert editor.preview.get_normalized_selection() == (2, 0, 2, 0)

def test_plain_paste_and_auto_ruby_share_one_undo_step(editor_clipboard, monkeypatch):
    editor, project, clipboard = editor_clipboard
    project.sentences[0].characters[0].linked_to_next = True
    before = deepcopy(project.sentences)

    def analyze(worker, tooltip, cleanup, finished, error, **kwargs):
        result = deepcopy(project)
        result.sentences[1].characters[0].linked_to_next = True
        result.sentences[1].characters[1].linked_to_next = False
        result.sentences[1].characters[0].set_ruby(Ruby(parts=[RubyPart("つき")]))
        finished(result)

    # 即使 Windows 未安装日语输入法，也走同一条后台注音路径。
    from importlib import import_module

    monkeypatch.setattr(import_module("strange_uta_game.__version__"), "VARIANT", "noWinIME")
    monkeypatch.setattr(editor, "_start_ruby_task", analyze)
    editor.preview.set_focus_position(0, 0)
    clipboard.setText("星\n月光")
    editor._on_paste_lyrics()
    assert [row.text for row in project.sentences] == ["A星", "月光BC", "DEF", "GHI"]
    assert [w.text for w in project.sentences[0].words] == ["A星"]
    assert [w.text for w in project.sentences[1].words] == ["月光B", "C"]
    assert editor.preview.get_normalized_selection() == (1, 1, 1, 1)
    assert project.sentences[1].characters[0].ruby.parts[0].text == "つき"
    after = deepcopy(project.sentences)
    editor._on_undo()
    assert project.sentences == before
    editor._on_redo()
    assert project.sentences == after
    assert editor.preview.get_normalized_selection() == (1, 1, 1, 1)

def test_paste_before_uses_clicked_character_inside_selection(editor_clipboard, monkeypatch):
    from qfluentwidgets import RoundMenu

    editor, project, clipboard = editor_clipboard
    view = editor.preview
    view.select_all_lyrics()
    view.resize(900, 500)
    view.grab()
    point = next(rect.center() for rect, line, char in view._char_hitboxes if (line, char) == (1, 0))
    clipboard.setText("[T]星")

    def choose_paste_before(menu, pos):
        next(action for action in menu.menuActions() if action.text() == "在此前粘贴").trigger()

    monkeypatch.setattr(RoundMenu, "exec", choose_paste_before)
    view._show_context_menu(QPoint(), point.x(), point.y())
    assert [row.text for row in project.sentences] == ["ABC", "星DEF", "GHI"]
    assert view.get_normalized_selection() == (1, 0, 1, 0)
    editor._on_undo()
    assert project.sentences[1].text == "DEF"

def test_cut_then_paste_returns_to_previous_character(editor_clipboard):
    editor, project, clipboard = editor_clipboard
    editor.preview.add_extended_selection_range(0, 1, 0, 2)
    event = _CopyKeyEvent(shift=False, key=Qt.Key.Key_X)
    editor._keyPressEvent_impl(event)

    assert event.accepted
    assert project.sentences[0].text == "A"
    assert editor.preview.get_normalized_selection() == (0, 0, 0, 0)
    editor._on_undo()
    assert project.sentences[0].text == "ABC"
    editor._on_redo()
    editor._on_paste_lyrics()
    assert project.sentences[0].text == "ABC"
    assert editor.preview.get_normalized_selection() == (0, 2, 0, 2)
