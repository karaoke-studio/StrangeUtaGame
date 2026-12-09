"""快捷键按键名共享辅助。

设置页按键录制（``_KeyCaptureButton``）与运行时按键解析
（``EditorInterface._qt_key_to_name``）必须使用同一套规则，否则设置页
存下的键名与运行时匹配不上。两处各自维护 ``_key_names`` 表，本模块集中
放置两者都需要、且容易写错的组合键还原逻辑。
"""

from __future__ import annotations

import sys

from PyQt6.QtCore import Qt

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
