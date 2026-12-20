"""Ctrl+Shift+数字 的按键名还原回归测试。

Windows 上 Qt 会把 ``Ctrl+Shift+3`` 解析成 Shift 后的符号键
（``Qt.Key.Key_NumberSign``）。若运行时与设置页只认 ``Key_0..Key_9``，
新默认键 ``CTRL+SHIFT+3`` 既无法触发也无法录入。
"""

import sys

import pytest
from PyQt6.QtCore import QEvent, Qt
from PyQt6.QtGui import QKeyEvent

from strange_uta_game.frontend.editor.timing_interface import EditorInterface
from strange_uta_game.frontend.key_names import (
    format_key_for_display,
    shifted_digit_key_name,
)
from strange_uta_game.frontend.settings.cards import _KeyCaptureButton

_CTRL_SHIFT = (
    Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier
)


@pytest.mark.parametrize(
    ("key", "expected"),
    [
        (Qt.Key.Key_Exclam, "1"),
        (Qt.Key.Key_At, "2"),
        (Qt.Key.Key_NumberSign, "3"),
        (Qt.Key.Key_Dollar, "4"),
        (Qt.Key.Key_Percent, "5"),
        (Qt.Key.Key_AsciiCircum, "6"),
        (Qt.Key.Key_Ampersand, "7"),
        (Qt.Key.Key_Asterisk, "8"),
        (Qt.Key.Key_ParenLeft, "9"),
        (Qt.Key.Key_ParenRight, "0"),
    ],
)
def test_shifted_digit_symbol_maps_back_to_digit(key, expected):
    assert shifted_digit_key_name(key, _CTRL_SHIFT) == expected


def test_shifted_digit_requires_ctrl():
    assert shifted_digit_key_name(Qt.Key.Key_NumberSign, Qt.KeyboardModifier.ShiftModifier) is None


def test_shifted_digit_ignores_plain_digits():
    # 普通 Ctrl+3 已由 Key_0..Key_9 分支处理，helper 不应重复认领。
    assert shifted_digit_key_name(Qt.Key.Key_3, _CTRL_SHIFT) is None


@pytest.mark.skipif(sys.platform != "win32", reason="VK 数字段仅 Windows 有意义")
def test_windows_virtual_key_fallback_handles_layout_symbol():
    """非 US 布局下 Shift+3 可能是本地字符键，用 VK_3 兜底。"""
    assert (
        shifted_digit_key_name(
            Qt.Key.Key_section,
            _CTRL_SHIFT,
            native_virtual_key=0x33,
        )
        == "3"
    )


def test_runtime_key_name_for_ctrl_shift_3():
    """运行时解析（EditorInterface._qt_key_to_name）必须得到 CTRL+SHIFT+3。"""
    assert (
        EditorInterface._qt_key_to_name(
            None,
            Qt.Key.Key_NumberSign,
            _CTRL_SHIFT,
            0x33,
            4,
        )
        == "CTRL+SHIFT+3"
    )


def test_capture_key_name_for_ctrl_shift_3():
    """设置页录制必须得到 CTRL+SHIFT+3，否则无法保存/回显该默认键。"""
    assert (
        _KeyCaptureButton._build_key_name(
            Qt.Key.Key_NumberSign,
            _CTRL_SHIFT,
            0x33,
            4,
        )
        == "CTRL+SHIFT+3"
    )


@pytest.mark.parametrize("key,playing,name", [
    (Qt.Key.Key_At, True, "SHIFT+2"),
    (Qt.Key.Key_Greater, False, "SHIFT+."),
])
def test_insert_ruby_pause_shortcuts(key, playing, name):
    shift = Qt.KeyboardModifier.ShiftModifier
    assert _KeyCaptureButton._build_key_name(key, shift) == name
    assert EditorInterface._qt_key_to_name(None, key, shift) == name
    assert EditorInterface._default_key_action(name, playing=playing) == "insert_ruby_pause"


def test_insert_ruby_pause_targets_current_checkpoint():
    from types import SimpleNamespace
    from strange_uta_game.backend.domain import Sentence

    sentence = Sentence.from_text("かな", "singer")
    pos = SimpleNamespace(line_idx=0, char_idx=1, checkpoint_idx=0)
    editor = EditorInterface.__new__(EditorInterface)
    editor._project = SimpleNamespace(sentences=[sentence])
    editor._timing_service = SimpleNamespace(get_current_position=lambda: pos)
    edits = []
    editor._execute_structural_edit = lambda label, mutate: edits.append(mutate())
    editor._execute_action("insert_ruby_pause", Qt.Key.Key_Period)
    assert edits == [(0, 1, 1, "checkpoints")]
    assert sentence.characters[0].check_count == 1
    assert sentence.characters[1].ruby.parts[1].text == "^"


def _check_mac_binding(monkeypatch, qtbot, key, modifiers, vk, expected):
    button = _KeyCaptureButton("")
    qtbot.addWidget(button)
    button.click()
    monkeypatch.setattr(sys, "platform", "darwin")
    button.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, key, modifiers, 0, vk, 0))
    button.keyReleaseEvent(QKeyEvent(QEvent.Type.KeyRelease, key, modifiers, 0, vk, 0))
    assert button.get_key_with_trigger() == f"{expected}:short"
    assert EditorInterface._qt_key_to_name(None, key, modifiers, vk, 0) == expected


@pytest.mark.parametrize(("vk", "expected"), [(0x33, "BACKSPACE"), (0x75, "DELETE")])
def test_mac_delete_keys_without_qt_key(monkeypatch, qtbot, vk, expected):
    """Qt 未给出键名时，退格和向前删除仍应触发不同的编辑操作。"""
    _check_mac_binding(
        monkeypatch,
        qtbot,
        Qt.Key.Key_unknown,
        Qt.KeyboardModifier.NoModifier,
        vk,
        expected,
    )


def test_mac_control_is_distinct_from_command_and_plain_keys(monkeypatch, qtbot):
    control = Qt.KeyboardModifier.MetaModifier
    command = Qt.KeyboardModifier.ControlModifier
    _check_mac_binding(monkeypatch, qtbot, Qt.Key.Key_A, control, 0, "META+A")
    _check_mac_binding(monkeypatch, qtbot, Qt.Key.Key_A, command, 0, "CTRL+A")
    _check_mac_binding(
        monkeypatch, qtbot, Qt.Key.Key_Z, control | command, 6, "CTRL+META+Z"
    )


@pytest.mark.parametrize(
    ("key", "vk", "expected"),
    [
        (Qt.Key.Key_A, 0, "ALT+A"),
        (Qt.Key.Key_Aring, 0, "ALT+A"),
        (Qt.Key.Key_ssharp, 1, "ALT+S"),
        (Qt.Key.Key_unknown, 0x2B, "ALT+COMMA"),
    ],
)
def test_mac_option_bindings(monkeypatch, qtbot, key, vk, expected):
    _check_mac_binding(
        monkeypatch, qtbot, key, Qt.KeyboardModifier.AltModifier, vk, expected
    )


def test_mac_option_command_digit_uses_the_base_key(monkeypatch, qtbot):
    modifiers = Qt.KeyboardModifier.AltModifier | Qt.KeyboardModifier.ControlModifier
    _check_mac_binding(
        monkeypatch, qtbot, Qt.Key.Key_sterling, modifiers, 0x14, "CTRL+ALT+3"
    )


@pytest.mark.parametrize(
    ("key", "mac", "win"),
    [
        ("CTRL+ALT+SHIFT+META+S", "⌃⌥⇧⌘S", "CTRL+ALT+SHIFT+META+S"),
        ("Ctrl+Up", "⌘↑", "Ctrl+Up"),
        ("CTRL+COMMA", "⌘,", "CTRL+,"),
        ("ALT++", "⌥+", "ALT++"),
        ("Backspace", "⌫", "Backspace"),
        ("Delete", "⌦", "Delete"),
    ],
)
def test_key_display_by_platform(key, mac, win):
    assert format_key_for_display(key, platform="darwin") == mac
    assert format_key_for_display(key, platform="win32") == win


def test_shortcut_button_keeps_original_binding(qtbot, monkeypatch):
    button = _KeyCaptureButton("")
    qtbot.addWidget(button)
    monkeypatch.setattr(sys, "platform", "darwin")
    button.set_key("CTRL+SHIFT+Z:long")
    assert button.text() == "⇧⌘Z" + button.tr(" (长)")
    assert button.get_key_with_trigger() == "CTRL+SHIFT+Z:long"
