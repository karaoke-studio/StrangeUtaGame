"""录制和匹配快捷键共用的按键名称。"""

from __future__ import annotations

import sys

from PyQt6.QtCore import Qt

_KEY_NAMES = {
    Qt.Key.Key_Space: "SPACE",
    Qt.Key.Key_Escape: "ESCAPE",
    Qt.Key.Key_F1: "F1",
    Qt.Key.Key_F2: "F2",
    Qt.Key.Key_F3: "F3",
    Qt.Key.Key_F4: "F4",
    Qt.Key.Key_F5: "F5",
    Qt.Key.Key_F6: "F6",
    Qt.Key.Key_F7: "F7",
    Qt.Key.Key_F8: "F8",
    Qt.Key.Key_F9: "F9",
    Qt.Key.Key_F10: "F10",
    Qt.Key.Key_F11: "F11",
    Qt.Key.Key_F12: "F12",
    Qt.Key.Key_Up: "UP",
    Qt.Key.Key_Down: "DOWN",
    Qt.Key.Key_Left: "LEFT",
    Qt.Key.Key_Right: "RIGHT",
    Qt.Key.Key_Return: "ENTER",
    Qt.Key.Key_Enter: "ENTER",
    Qt.Key.Key_Tab: "TAB",
    Qt.Key.Key_Backspace: "BACKSPACE",
    Qt.Key.Key_Delete: "DELETE",
    Qt.Key.Key_Home: "HOME",
    Qt.Key.Key_End: "END",
    Qt.Key.Key_PageUp: "PAGEUP",
    Qt.Key.Key_PageDown: "PAGEDOWN",
    Qt.Key.Key_Insert: "INSERT",
    # 逗号用于分隔多个绑定，按键本身以 COMMA 保存。
    Qt.Key.Key_Comma: "COMMA",
    Qt.Key.Key_Period: ".",
    Qt.Key.Key_Greater: ".",
    Qt.Key.Key_At: "2",
    Qt.Key.Key_Slash: "/",
    Qt.Key.Key_Semicolon: ";",
    Qt.Key.Key_Apostrophe: "'",
    Qt.Key.Key_BracketLeft: "[",
    Qt.Key.Key_BracketRight: "]",
    Qt.Key.Key_Backslash: "\\",
    Qt.Key.Key_Minus: "-",
    Qt.Key.Key_Equal: "=",
    Qt.Key.Key_QuoteLeft: "`",
}

# Windows 上 Qt 对 ``Ctrl+Shift+<数字>`` 返回的是 Shift 后的符号键
# （例如 US 布局 Ctrl+Shift+3 → ``Qt.Key.Key_NumberSign``）。快捷键系统
# 以物理基础键名存储，故把 US 布局的 Shift+数字符号还原成基础数字。
_SHIFTED_DIGIT_KEYS = {
    Qt.Key.Key_Exclam: "1",
    Qt.Key.Key_At: "2",
    Qt.Key.Key_NumberSign: "3",
    Qt.Key.Key_Dollar: "4",
    Qt.Key.Key_Percent: "5",
    Qt.Key.Key_AsciiCircum: "6",
    Qt.Key.Key_Ampersand: "7",
    Qt.Key.Key_Asterisk: "8",
    Qt.Key.Key_ParenLeft: "9",
    Qt.Key.Key_ParenRight: "0",
}


def shifted_digit_key_name(
    key,
    modifiers,
    native_virtual_key: int = 0,
) -> str | None:
    """返回 ``Ctrl+Shift+<数字>`` 的基础数字名（``"0"``..``"9"``），否则 None。

    - 只处理带 Ctrl 的组合，避免影响普通符号键（``Shift+3`` 等）的既有行为；
    - US 布局符号表优先；
    - Windows 上再用原生虚拟键码 ``VK_0``..``VK_9`` 兜底非 US 布局
      （此时 ``key()`` 可能是 ``Key_section`` 等本地字符）。macOS 的
      ``nativeVirtualKey`` 是 Carbon ``kVK_*`` 编码，绝不能按 VK 数字段解释，
      因此该兜底严格限定 win32。
    """
    if not (modifiers & Qt.KeyboardModifier.ControlModifier):
        return None
    name = _SHIFTED_DIGIT_KEYS.get(key)
    if name is not None:
        return name
    if sys.platform == "win32" and 0x30 <= int(native_virtual_key or 0) <= 0x39:
        return chr(int(native_virtual_key))
    return None


def qt_key_to_name(
    key: int,
    modifiers: Qt.KeyboardModifier = Qt.KeyboardModifier.NoModifier,
    native_virtual_key: int = 0,
    native_scan_code: int = 0,
) -> str | None:
    """按配置格式组合修饰键和主键，无法识别主键时返回 None。"""
    if Qt.Key.Key_A <= key <= Qt.Key.Key_Z or Qt.Key.Key_0 <= key <= Qt.Key.Key_9:
        # Qt 已还原字母和数字时，保留当前键盘布局。
        name = chr(key)
    else:
        name = _KEY_NAMES.get(key) or shifted_digit_key_name(
            key, modifiers, native_virtual_key
        )
        if sys.platform == "darwin":
            from strange_uta_game.frontend.macos_keymap import macos_vk_to_key_name

            # Option 可能把数字或字母变成符号，先用原生键码识别实际按键。
            if modifiers & Qt.KeyboardModifier.AltModifier:
                if native_virtual_key == 0 and key in (Qt.Key.Key_Aring, ord("å")):
                    name = "A"
                else:
                    name = (
                        macos_vk_to_key_name(native_virtual_key, native_scan_code)
                        or name
                    )
            elif name is None:
                name = macos_vk_to_key_name(native_virtual_key, native_scan_code)
    if name is None:
        return None

    parts = []
    if modifiers & Qt.KeyboardModifier.ControlModifier:
        parts.append("CTRL")
    if modifiers & Qt.KeyboardModifier.AltModifier:
        parts.append("ALT")
    if modifiers & Qt.KeyboardModifier.ShiftModifier:
        parts.append("SHIFT")
    # Qt 把 Command 报为 Control，把物理 Control 报为 Meta。
    if sys.platform == "darwin" and modifiers & Qt.KeyboardModifier.MetaModifier:
        parts.append("META")
    parts.append(name)
    return "+".join(parts)


_MAC_MODIFIERS = {"META": "⌃", "ALT": "⌥", "SHIFT": "⇧", "CTRL": "⌘"}
_MAC_KEYS = {
    "UP": "↑",
    "DOWN": "↓",
    "LEFT": "←",
    "RIGHT": "→",
    "BACKSPACE": "⌫",
    "DELETE": "⌦",
    "TAB": "⇥",
    "ENTER": "↩",
    "ESCAPE": "⎋",
    "SPACE": "Space",
    "HOME": "↖",
    "END": "↘",
    "PAGEUP": "⇞",
    "PAGEDOWN": "⇟",
    "COMMA": ",",
}


def format_key_for_display(key: str, *, platform: str | None = None) -> str:
    """把单个键名或组合键格式化为界面标签，保留配置中的原始键名。"""
    if (platform or sys.platform) != "darwin":
        return key.replace("COMMA", ",")

    modifiers = set()
    key = key.upper()
    while key:
        modifier, _, rest = key.partition("+")
        if modifier not in _MAC_MODIFIERS:
            break
        modifiers.add(modifier)
        key = rest
    prefix = "".join(
        symbol for name, symbol in _MAC_MODIFIERS.items() if name in modifiers
    )
    return prefix + _MAC_KEYS.get(key, key)
