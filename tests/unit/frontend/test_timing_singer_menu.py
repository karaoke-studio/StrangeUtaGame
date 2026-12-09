"""打轴工具栏「演唱者相关」菜单里的自动和声入口。"""

from __future__ import annotations

from types import SimpleNamespace

from PyQt6.QtWidgets import QWidget

from strange_uta_game.frontend.editor.timing.toolbar import EditorToolBar
from strange_uta_game.frontend.editor.timing_interface import EditorInterface


def test_toolbar_singer_menu_contains_auto_chorus(qapp):
    bar = EditorToolBar()
    try:
        texts = [action.text() for action in bar.btn_singer.menu().actions()]
        assert "按符号自动识别和声" in texts
    finally:
        bar.deleteLater()


def test_toolbar_auto_chorus_action_emits_signal(qapp):
    bar = EditorToolBar()
    received: list[int] = []
    bar.auto_chorus_clicked.connect(lambda: received.append(1))
    try:
        action = next(
            action
            for action in bar.btn_singer.menu().actions()
            if action.text() == "按符号自动识别和声"
        )
        action.trigger()
        assert received == [1]
    finally:
        bar.deleteLater()


def test_timing_menu_delegates_to_singer_page():
    class _FakePage:
        def __init__(self):
            self.parents: list = []

        def run_auto_chorus_from_menu(self, parent=None):
            self.parents.append(parent)

    page = _FakePage()
    editor = SimpleNamespace(_find_singer_page=lambda: page)

    EditorInterface._on_auto_chorus_clicked(editor)

    assert page.parents == [editor]


def test_find_singer_page_walks_parent_chain(qapp):
    host = QWidget()
    host.singerInterface = object()
    child = QWidget(host)
    try:
        assert EditorInterface._find_singer_page(child) is host.singerInterface
    finally:
        child.deleteLater()
        host.deleteLater()
