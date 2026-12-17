"""Browser-style middle-button autoscroll (frontend/middle_autoscroll.py)."""

from __future__ import annotations

import pytest
from PyQt6.QtCore import QEvent, QPoint, QPointF, Qt
from PyQt6.QtGui import QGuiApplication, QKeyEvent, QMouseEvent
from PyQt6.QtWidgets import (
    QApplication,
    QListWidget,
    QAbstractItemView,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from strange_uta_game.backend.domain import Character, Project, Sentence, Singer
from strange_uta_game.frontend import middle_autoscroll
from strange_uta_game.frontend.editor.timing.karaoke_preview import KaraokePreview
from strange_uta_game.frontend.middle_autoscroll import (
    exclude_from_middle_autoscroll,
    install_middle_autoscroll,
)

_APP_HOLDER = []


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    _APP_HOLDER.append(app)
    yield app


class _Recorder(QWidget):
    def __init__(self) -> None:
        super().__init__()
        self.events: list[tuple[QEvent.Type, Qt.MouseButton]] = []
        self.setMinimumHeight(3000)

    def mousePressEvent(self, event):  # noqa: N802
        self.events.append((event.type(), event.button()))

    def mouseReleaseEvent(self, event):  # noqa: N802
        self.events.append((event.type(), event.button()))


@pytest.fixture
def env(qapp, monkeypatch):
    scroller = install_middle_autoscroll(qapp)
    assert scroller is install_middle_autoscroll(qapp)  # idempotent
    windows: list[QWidget] = []
    cursor = {"pos": QPoint(0, 0)}
    monkeypatch.setattr(scroller, "_cursor", lambda: QPoint(cursor["pos"]))
    monkeypatch.setattr(
        QApplication, "activeWindow", staticmethod(lambda: windows[-1] if windows else None)
    )
    monkeypatch.setattr(
        QGuiApplication, "mouseButtons", staticmethod(lambda: Qt.MouseButton.MiddleButton)
    )
    yield scroller, windows, cursor
    scroller.stop()
    scroller._swallow_releases.clear()
    scroller._swallow_context_menu = False
    for window in windows:
        window.close()
        window.deleteLater()
    QApplication.processEvents()


def _scroll_area(windows) -> tuple[QScrollArea, _Recorder]:
    area = QScrollArea()
    content = _Recorder()
    area.setWidget(content)
    area.setWidgetResizable(True)
    area.resize(300, 300)
    area.show()
    QApplication.processEvents()
    windows.append(area)
    return area, content


def _mouse(widget, kind, button=Qt.MouseButton.MiddleButton, point=QPoint(20, 20)):
    held = Qt.MouseButton.NoButton if kind == QEvent.Type.MouseButtonRelease else button
    event = QMouseEvent(
        kind, QPointF(point), QPointF(widget.mapToGlobal(point)), button, held,
        Qt.KeyboardModifier.NoModifier,
    )
    return QApplication.sendEvent(widget, event)


def _tick(scroller, cursor, dy: int, seconds: float) -> None:
    cursor["pos"] = scroller._anchor + QPoint(0, dy)
    scroller._last_tick -= seconds
    scroller._tick()


def test_held_middle_button_scrolls_faster_further_from_anchor(env):
    scroller, windows, cursor = env
    area, content = _scroll_area(windows)
    bar = area.verticalScrollBar()
    assert bar.maximum() > 0

    _mouse(content, QEvent.Type.MouseButtonPress)
    assert scroller.active and scroller.target_widget is area
    assert content.events == []  # the press belongs to autoscroll
    _tick(scroller, cursor, 5, 0.1)  # dead zone
    assert bar.value() == 0
    _tick(scroller, cursor, 110, 0.1)  # 100 px past the dead zone: 800 px/s
    assert 70 <= bar.value() <= 90
    _tick(scroller, cursor, -110, 0.05)
    assert 30 <= bar.value() <= 50
    _mouse(content, QEvent.Type.MouseButtonRelease)  # moved, so releasing stops
    assert not scroller.active
    assert content.events == []


def test_middle_click_sticks_until_next_click_which_does_nothing_else(env):
    scroller, windows, cursor = env
    area, content = _scroll_area(windows)

    _mouse(content, QEvent.Type.MouseButtonPress)
    _mouse(content, QEvent.Type.MouseButtonRelease)  # no movement: keep scrolling
    assert scroller.active
    _tick(scroller, cursor, 60, 0.1)
    assert area.verticalScrollBar().value() > 0
    _mouse(content, QEvent.Type.MouseButtonPress, Qt.MouseButton.LeftButton)
    assert not scroller.active
    _mouse(content, QEvent.Type.MouseButtonRelease, Qt.MouseButton.LeftButton)
    assert content.events == []  # neither half of the ending click got through
    _mouse(content, QEvent.Type.MouseButtonPress, Qt.MouseButton.LeftButton)
    assert content.events == [(QEvent.Type.MouseButtonPress, Qt.MouseButton.LeftButton)]


def test_escape_ends_autoscroll_and_other_keys_pass_through(env):
    scroller, windows, _cursor = env
    area, content = _scroll_area(windows)

    _mouse(content, QEvent.Type.MouseButtonPress)
    _mouse(content, QEvent.Type.MouseButtonRelease)
    override = QKeyEvent(QEvent.Type.ShortcutOverride, Qt.Key.Key_Escape, Qt.KeyboardModifier.NoModifier)
    assert scroller.eventFilter(content, override) is True
    assert override.isAccepted() and scroller.active
    escape = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Escape, Qt.KeyboardModifier.NoModifier)
    assert scroller.eventFilter(content, escape) is True
    assert not scroller.active

    _mouse(content, QEvent.Type.MouseButtonPress)
    _mouse(content, QEvent.Type.MouseButtonRelease)
    shift = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Shift, Qt.KeyboardModifier.ShiftModifier)
    assert scroller.eventFilter(content, shift) is False and scroller.active
    space = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Space, Qt.KeyboardModifier.NoModifier)
    assert scroller.eventFilter(content, space) is False  # the key still does its job
    assert not scroller.active


def test_views_that_cannot_scroll_or_opt_out_keep_the_middle_button(env):
    scroller, windows, _cursor = env
    area, content = _scroll_area(windows)

    exclude_from_middle_autoscroll(content)
    _mouse(content, QEvent.Type.MouseButtonPress)
    assert not scroller.active
    assert content.events == [(QEvent.Type.MouseButtonPress, Qt.MouseButton.MiddleButton)]

    content.setProperty(middle_autoscroll.OPT_OUT_PROPERTY, None)
    content.setMinimumHeight(10)
    area.resize(300, 300)
    QApplication.processEvents()
    assert area.verticalScrollBar().maximum() == 0
    assert scroller.target_for(content) is None
    # The scrollbar keeps its own middle-button behaviour.
    assert scroller.target_for(area.verticalScrollBar()) is None


def test_nested_view_without_vertical_range_scrolls_the_outer_one(env):
    scroller, windows, _cursor = env
    area, content = _scroll_area(windows)
    inner = QScrollArea(content)
    inner.setWidget(QWidget())
    inner.resize(200, 100)
    child = inner.widget()
    assert scroller.target_for(child).widget is area


def test_item_view_scrolling_per_item_converts_pixels_to_rows(env):
    scroller, windows, cursor = env
    view = QListWidget()
    view.addItems([f"row {i}" for i in range(500)])
    view.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerItem)
    view.resize(200, 200)
    view.show()
    QApplication.processEvents()
    windows.append(view)
    row = view.sizeHintForRow(0)
    assert row > 1

    _mouse(view.viewport(), QEvent.Type.MouseButtonPress)
    assert scroller.target_widget is view
    _tick(scroller, cursor, 110, 0.5)  # 400 px
    assert abs(view.verticalScrollBar().value() - 400 // row) <= 1


def test_fluent_smooth_scrollbar_follows_after_autoscroll(env):
    from qfluentwidgets import ScrollArea, SmoothScrollArea

    scroller, windows, cursor = env
    for area_class in (ScrollArea, SmoothScrollArea):
        area = area_class()
        content = _Recorder()
        area.setWidget(content)
        area.setWidgetResizable(True)
        area.resize(300, 300)
        area.show()
        QApplication.processEvents()
        windows.append(area)

        _mouse(content, QEvent.Type.MouseButtonPress)
        _tick(scroller, cursor, 110, 0.25)
        value = area.verticalScrollBar().value()
        assert value > 0
        _mouse(content, QEvent.Type.MouseButtonRelease)
        assert not scroller.active
        smooth = next(
            child for child in area.children()
            if getattr(child, "partnerBar", None) is area.verticalScrollBar()
        )
        # The next wheel step must continue from here, not jump back to 0.
        smooth.scrollValue(10, useAni=False)
        assert area.verticalScrollBar().value() == value + 10


def _project(lines: int) -> Project:
    project = Project()
    project.singers.clear()
    singer = Singer(name="Default", is_default=True)
    project.singers.append(singer)
    for index in range(lines):
        chars = [Character(char=ch, singer_id=singer.id) for ch in f"line{index}"]
        chars[-1].is_sentence_end = True
        project.add_sentence(Sentence(singer_id=singer.id, characters=chars))
    return project


def test_lyric_preview_scrolls_lines_with_the_middle_button(env):
    scroller, windows, cursor = env
    preview = KaraokePreview()
    preview.resize(800, 500)
    preview.set_project(_project(40))
    preview.show()
    QApplication.processEvents()
    windows.append(preview)
    interactions = []
    preview.user_interaction_during_auto_scroll.connect(lambda: interactions.append(1))
    focus_before = (preview._focus_line_idx, preview._focus_char_idx)

    _mouse(preview, QEvent.Type.MouseButtonPress, point=QPoint(200, 250))
    assert scroller.target_widget is preview
    line_height = preview.height() / preview._visible_lines
    _tick(scroller, cursor, 110, 0.5)  # 400 px downwards
    assert preview._scroll_center_line == pytest.approx(400 / line_height, abs=0.05)
    assert preview._scrollbar.value() == round(preview._scroll_center_line * preview._SCROLL_SCALE)
    assert interactions  # automatic follow is suspended, as with the wheel
    _tick(scroller, cursor, -1000, 5.0)
    assert preview._scroll_center_line == 0.0  # clamped to the first line
    _mouse(preview, QEvent.Type.MouseButtonRelease, point=QPoint(200, 250))
    assert not scroller.active
    assert (preview._focus_line_idx, preview._focus_char_idx) == focus_before


def test_single_line_preview_does_not_start_or_select_with_middle(env):
    scroller, windows, _cursor = env
    preview = KaraokePreview()
    preview.resize(800, 500)
    preview.set_project(_project(1))
    preview.show()
    QApplication.processEvents()
    windows.append(preview)
    focus_before = (preview._focus_line_idx, preview._focus_char_idx, preview._focus_explicit)
    for point in [rect.center() for rect, *_ in preview._char_hitboxes[:1]] or [QPoint(200, 250)]:
        _mouse(preview, QEvent.Type.MouseButtonPress, point=point)
        _mouse(preview, QEvent.Type.MouseButtonRelease, point=point)
    assert not scroller.active
    assert (preview._focus_line_idx, preview._focus_char_idx, preview._focus_explicit) == focus_before
