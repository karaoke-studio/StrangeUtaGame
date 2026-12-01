"""供后端生成面向用户的消息，独立运行时无需安装 Qt。"""

from __future__ import annotations

from collections.abc import Callable


_translate: Callable[[str, str], str] | None = None


def set_message_translator(translate: Callable[[str, str], str]) -> None:
    """由界面注册查词函数，每次生成消息时使用当时生效的语言。"""
    global _translate
    _translate = translate


def ui_text(source: str) -> str:
    """翻译程序自己的文本模板；调用方再填入路径、歌词或异常详情。"""
    return _translate("BackendMessages", source) if _translate else source


def translate_noop(context: str, source: str) -> str:
    """标记需要抽取的静态源串，保留原值以便在控件显示时按当前语言翻译。"""
    return source
