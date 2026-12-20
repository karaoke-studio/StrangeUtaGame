"""编辑器界面模块。

包含打轴界面、行详情对话框和已废弃的全文本编辑界面。
"""

from .timing_interface import (
    EditorInterface,
    TransportBar,
    KaraokePreview,
    TimelineWidget,
    EditorToolBar,
)
from .line_detail_dialog import LineDetailDialog
from .fulltext_interface import RubyInterface

__all__ = (
    "EditorInterface",
    "LineDetailDialog",
    "RubyInterface",
    "TransportBar",
    "KaraokePreview",
    "TimelineWidget",
    "EditorToolBar",
)
