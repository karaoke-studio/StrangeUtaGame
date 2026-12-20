"""直接推进 Qt 动画时钟，验证中间帧、输入和收尾，不依赖机器帧率。"""

import pytest
from PyQt6.QtCore import (
    QAbstractAnimation,
    QEvent,
    QMimeData,
    QPoint,
    QPointF,
    QRectF,
    Qt,
    QUrl,
)
from PyQt6.QtGui import (
    QColor,
    QDragEnterEvent,
    QDragLeaveEvent,
    QDropEvent,
    QIcon,
    QMouseEvent,
    QPainter,
    QPixmap,
)
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QPushButton, QStackedWidget, QStyle, QWidget
from qfluentwidgets import Action, MenuAnimationType, Pivot, RoundMenu

from strange_uta_game.frontend import fluent_widgets, ui_motion
from strange_uta_game.frontend.fluent_widgets import RangeSlider, WorkspaceSwitcher
from strange_uta_game.frontend.theme import ThemeMode, theme
from strange_uta_game.frontend.ui_motion import (
    ActionButton,
    PrimaryActionButton,
    _TransitionLayer,
    sync_indicator,
    transition,
)


def _color_at(frame, x, y):
    ratio = frame.devicePixelRatio()
    return frame.toImage().pixelColor(round(x * ratio), round(y * ratio))


class _Page(QWidget):
    def __init__(self, color):
        super().__init__()
        self.color = QColor(color)
        self.paints = 0

    def paintEvent(self, event):  # noqa: N802
        self.paints += 1
        with QPainter(self) as painter:
            painter.fillRect(self.rect(), self.color)
            painter.fillRect(100, 0, 2, self.height(), Qt.GlobalColor.black)
            painter.fillRect(0, 100, self.width(), 2, Qt.GlobalColor.black)


@pytest.fixture
def stack(qtbot):
    stack = QStackedWidget()
    qtbot.addWidget(stack)
    stack.resize(440, 120)
    stack.addWidget(_Page("#d34c7a"))
    stack.addWidget(_Page("#2378b1"))
    stack.show()
    return stack


def test_page_change_is_immediate_and_interrupts_from_visible_frame(stack, qapp):
    old = stack.currentWidget()
    target = stack.widget(1)
    with transition(stack, 1):
        stack.setCurrentWidget(target)
    layer = stack.findChild(_TransitionLayer)
    assert layer.isVisible() and layer.geometry() == stack.rect()
    assert stack.currentWidget() is target and target.pos() == QPoint()
    assert _color_at(layer.grab(), 30, 20) == old.color
    qapp.processEvents()
    paints = target.paints
    layer.motion.setCurrentTime(100)
    midway = layer.grab()
    # 正向进入时黑色竖线仍在最终位置右边约 4 px。
    assert _color_at(midway, 105, 30) == QColor("black")
    assert _color_at(midway, 101, 30) == target.color
    assert target.paints == paints

    with transition(stack, -1):
        stack.setCurrentWidget(old)
    assert layer.grab().toImage() == midway.toImage()
    qapp.processEvents()
    layer.motion.setCurrentTime(100)
    assert _color_at(layer.grab(), 97, 30) == QColor("black")
    layer.motion.setCurrentTime(layer.motion.duration())
    assert layer.isHidden() and layer._old.isNull() and layer._new.isNull()
    assert stack.currentWidget() is old and old.pos() == QPoint()


def test_vertical_slide_moves_only_along_sidebar_and_fills_exposed_edge(stack, qapp):
    stack.resize(320, 440)
    for index, direction, line_y, edge_y in ((1, 1, 105, 1), (0, -1, 97, 438)):
        with transition(stack, direction, orientation=Qt.Orientation.Vertical):
            stack.setCurrentIndex(index)
        qapp.processEvents()
        layer = stack.findChild(_TransitionLayer)
        layer.motion.setCurrentTime(100)
        frame = layer.grab()
        # 横线沿 Y 轴移动，竖线位置不变。新旧画面在上下两端都不能露底。
        assert _color_at(frame, 30, line_y) == QColor("black")
        assert _color_at(frame, 30, 101) == stack.currentWidget().color
        assert _color_at(frame, 101, 30) == QColor("black")
        assert _color_at(frame, 30, edge_y) == theme.bg_primary
        assert stack.currentWidget().pos() == QPoint()
    layer.motion.setCurrentTime(layer.motion.duration())
    assert layer.isHidden()


def test_same_turn_switches_capture_only_the_final_target(stack, qapp, monkeypatch):
    captured = []
    capture = ui_motion._capture

    def record(surface):
        captured.append(surface.currentIndex())
        return capture(surface)

    monkeypatch.setattr(ui_motion, "_capture", record)
    stack.addWidget(_Page("#2d9571"))
    for index in (1, 2):
        with transition(stack, 1):
            stack.setCurrentIndex(index)
    stack.currentWidget().color = QColor("#096342")
    qapp.processEvents()
    assert captured == [0, 2]
    layer = stack.findChild(_TransitionLayer)
    assert _color_at(layer._new, 10, 10) == QColor("#096342")


def test_nested_navigation_captures_the_requested_tab_once(stack, qapp):
    tabs = QStackedWidget()
    tabs.addWidget(_Page("#223344"))
    tabs.addWidget(_Page("#882211"))
    stack.addWidget(tabs)
    with transition(stack, 2):
        stack.setCurrentWidget(tabs)
    with transition(tabs, 1):
        tabs.setCurrentIndex(1)
    qapp.processEvents()
    layers = stack.findChildren(_TransitionLayer)
    assert len(layers) == 1
    assert _color_at(layers[0]._new, 20, 20) == QColor("#882211")

    # 已开始过渡后，程序化子页跳转也不能再次抓到父层旧画面。
    with transition(tabs, -1):
        tabs.setCurrentIndex(0)
    qapp.processEvents()
    assert layers[0].isHidden()
    layer = tabs.findChild(_TransitionLayer)
    assert _color_at(layer._new, 20, 20) == QColor("#223344")


@pytest.mark.parametrize(
    "action", ["click", "key", "resize", "hide", "disable", "theme", "dpi"]
)
def test_page_change_cancels_without_swallowing_input(stack, action, qapp):
    button = QPushButton("Next", stack.widget(1))
    clicked = []
    button.clicked.connect(clicked.append)
    with transition(stack, 1):
        stack.setCurrentIndex(1)
    layer = stack.findChild(_TransitionLayer)
    assert layer.isVisible()
    if action not in ("hide", "dpi"):
        qapp.processEvents()
        assert layer.motion.state() == QAbstractAnimation.State.Running
    if action == "click":
        assert stack.childAt(button.geometry().center()) is button
        QTest.mouseClick(button, Qt.MouseButton.LeftButton)
        assert clicked == [False]
    elif action == "key":
        QTest.keyClick(button, Qt.Key.Key_Space)
        assert clicked == [False]
    elif action == "resize":
        stack.resize(480, 160)
    elif action == "hide":
        stack.hide()
        stack.show()
    elif action == "disable":
        stack.setEnabled(False)
    elif action == "theme":
        theme.changing.emit()
    else:
        qapp.sendEvent(stack, QEvent(QEvent.Type.DevicePixelRatioChange))
    qapp.processEvents()
    assert layer.isHidden() and layer._old.isNull() and layer._new.isNull()
    assert layer.motion.state() == QAbstractAnimation.State.Stopped


def test_incompatible_pixel_ratios_drop_both_frames(stack, qapp, monkeypatch):
    with transition(stack, 1):
        stack.setCurrentIndex(1)
    layer = stack.findChild(_TransitionLayer)
    incoming = QPixmap(layer._old.size())
    incoming.setDevicePixelRatio(layer._old.devicePixelRatio() * 2)
    monkeypatch.setattr(ui_motion, "_capture", lambda _: incoming)
    qapp.processEvents()
    assert layer.isHidden() and layer._old.isNull() and layer._new.isNull()
    assert stack.currentIndex() == 1


def test_no_snapshots_for_hidden_same_page_or_reduced_motion(stack, monkeypatch):
    def unexpected_capture(_surface):
        pytest.fail("instant switch should not render a snapshot")

    monkeypatch.setattr(ui_motion, "_capture", unexpected_capture)
    with transition(stack, 0):
        stack.setCurrentIndex(0)
    stack.hide()
    with transition(stack, 1):
        stack.setCurrentIndex(1)
    stack.show()
    monkeypatch.setattr(stack, "style", lambda: _NoMotionStyle())
    with transition(stack, -1):
        stack.setCurrentIndex(0)
    assert stack.currentIndex() == 0
    assert stack.findChild(_TransitionLayer) is None


class _NoMotionStyle:
    def styleHint(self, hint, _option, _widget):  # noqa: N802
        assert hint == QStyle.StyleHint.SH_Widget_Animate
        return 0


def test_fluent_indicator_follows_page_duration_and_hidden_selection(qtbot):
    pivot = Pivot()
    qtbot.addWidget(pivot)
    pivot.addItem("a", "First")
    pivot.addItem("b", "Second")
    pivot.setCurrentItem("a")
    sync_indicator(pivot, pivot.slideAni)
    assert pivot.slideAni.state() == QAbstractAnimation.State.Stopped
    pivot.show()
    pivot.setCurrentItem("b")
    sync_indicator(pivot, pivot.slideAni)
    group = pivot.slideAni.currentAni
    assert group.duration() == 200
    group.setCurrentTime(group.duration())
    assert pivot.slideAni.geometry == pivot.currentIndicatorGeometry()


def test_popup_respects_direction_disabling_and_early_close(qtbot):
    menu = RoundMenu()
    qtbot.addWidget(menu)
    menu.addAction(Action("One"))
    menu.addAction(Action("Two"))
    point = menu.screen().availableGeometry().center()
    menu.exec(point, aniType=MenuAnimationType.PULL_UP)
    manager = menu.aniManager
    assert manager.ani.duration() == manager.opacityAni.duration() == 120
    assert manager.ani.startValue().y() > manager.ani.endValue().y()
    assert manager.ani.endValue().y() + menu.height() == point.y() + 2
    manager.aniGroup.setCurrentTime(24)
    menu.hide()
    assert manager.aniGroup.state() == QAbstractAnimation.State.Stopped

    for kwargs in ({"ani": False}, {"aniType": MenuAnimationType.NONE}):
        menu.exec(point, **kwargs)
        assert menu.aniManager.aniGroup.state() == QAbstractAnimation.State.Stopped
        assert menu.windowOpacity() == 1.0
        menu.hide()


def test_dark_light_reveal_preserves_both_colors_in_midframe(qtbot, qapp):
    window = _Page("#fcfcfc")
    qtbot.addWidget(window)
    window.resize(440, 120)
    anchor = QWidget(window)
    anchor.setGeometry(370, 35, 50, 40)
    window.show()
    original = theme.mode
    try:
        with transition(window, origin=anchor):
            theme.mode = ThemeMode.LIGHT if theme.is_dark else ThemeMode.DARK
            window.color = QColor("#222222")
        qapp.processEvents()
        layer = window.findChild(_TransitionLayer)
        layer.motion.setCurrentTime(layer.motion.duration() // 3)
        frame = layer.grab()
        assert _color_at(frame, 395, 55) == QColor("#222222")
        assert _color_at(frame, 15, 55) == QColor("#fcfcfc")
        layer.motion.setCurrentTime(layer.motion.duration())
        assert layer.isHidden()
    finally:
        theme.mode = original


@pytest.mark.parametrize("factory", [ActionButton, PrimaryActionButton])
def test_hover_reverses_and_press_does_not_move_the_button(qtbot, factory):
    button = factory("Action")
    qtbot.addWidget(button)
    button.show()
    geometry = button.geometry()
    button._set_hover(True)
    button._hover.setCurrentTime(50)
    progress = button.hover_progress()
    assert 0 < progress < 1
    button._set_hover(False)
    assert button.hover_progress() == progress
    assert button._hover.direction() == QAbstractAnimation.Direction.Backward
    normal = button.grab()
    QTest.mousePress(button, Qt.MouseButton.LeftButton)
    assert button.geometry() == geometry
    assert button.grab().toImage() != normal.toImage()
    QTest.mouseRelease(button, Qt.MouseButton.LeftButton)
    button.setEnabled(False)
    assert button.hover_progress() == 0
    button.setEnabled(True)
    button._set_hover(True)
    button.hide()
    assert button._hover.state() == QAbstractAnimation.State.Stopped
    assert button.hover_progress() == 0


class _SolidIcon:
    def icon(self, *, color):
        image = QPixmap(15, 15)
        image.fill(color)
        return QIcon(image)


def test_switcher_ink_tracks_the_moving_thumb_and_retargets(qtbot, monkeypatch):
    monkeypatch.setattr(fluent_widgets, "themeColor", lambda: QColor("#134386"))
    switch = WorkspaceSwitcher()
    qtbot.addWidget(switch)
    first, middle, last = [
        switch.addItem(key, "", icon=_SolidIcon()) for key in ("a", "b", "c")
    ]
    switch.resize(400, 32)
    switch.show()
    calls = []
    switch.currentItemChanged.connect(calls.append)
    switch.setCurrentItem("c")
    assert switch.currentRouteKey() == "c" and last.isChecked()
    assert switch._current_thumb_rect() == QRectF(first.geometry())
    # OutCubic 在 37 ms 左右经过中间按钮，只有药丸内的图标应变白。
    switch._animation.setCurrentTime(37)
    thumb = switch._current_thumb_rect()
    assert thumb.contains(QPointF(middle.geometry().center()))
    frame = switch.grab()
    assert _color_at(frame, middle.geometry().center().x(), 16) == QColor("white")
    assert _color_at(frame, last.geometry().center().x(), 16) != QColor("white")
    switch.setCurrentItem("a")
    assert switch._current_thumb_rect() == thumb
    assert calls == ["c", "a"]
    switch.resize(510, 32)
    assert switch._current_thumb_rect() == QRectF(first.geometry())
    switch.setCurrentItem("b")
    switch.hide()
    assert switch._animation.state() == QAbstractAnimation.State.Stopped
    switch.show()
    assert switch._current_thumb_rect() == QRectF(middle.geometry())
    monkeypatch.setattr(fluent_widgets, "themeColor", lambda: QColor("#ffb8bb"))
    assert switch.thumb_text_color().lightness() < 50


def test_waveform_navigation_stays_at_top_while_sections_collapse(qtbot, qapp):
    from strange_uta_game.frontend.editor.timing.waveform_advanced_dialog import (
        WaveformAdvancedDialog,
    )

    dialog = WaveformAdvancedDialog({"display_mode": "dual"})
    qtbot.addWidget(dialog)
    dialog.resize(560, 660)
    dialog.show()
    qapp.processEvents()
    mode = dialog.mode_switcher
    common_row = dialog.common_navigation.parentWidget()
    mode_y, common_y = mode.y(), common_row.y()
    for route in ("spectrum", "waveform", "dual"):
        mode.setCurrentItem(route)
        # 先排卡片内部，再让滚动区按新高度布局，覆盖最容易跳动的那一帧。
        dialog._mode_group.layout().activate()
        assert mode.y() == mode_y
        qapp.processEvents()
        assert mode.y() == mode_y
    for route in ("tags", "grid"):
        dialog.common_navigation.setCurrentItem(route)
        dialog._common_group.layout().activate()
        assert common_row.y() == common_y
        qapp.processEvents()
        assert common_row.y() == common_y


def test_range_handle_hover_is_visual_only(qtbot, qapp):
    slider = RangeSlider()
    qtbot.addWidget(slider)
    slider.resize(300, 22)
    slider.show()
    changes = []
    slider.rangeChanged.connect(lambda *_: changes.append("changed"))
    slider.rangeCommitted.connect(lambda *_: changes.append("committed"))
    # Windows 下 QTest.mouseMove 依赖系统光标和可见窗口，直接投递无按键的移动事件。
    point = QPointF(11, 11)
    qapp.sendEvent(
        slider,
        QMouseEvent(
            QEvent.Type.MouseMove,
            point,
            slider.mapToGlobal(point),
            Qt.MouseButton.NoButton,
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
        ),
    )
    motion = slider._handle_motion["low"]
    motion.setCurrentTime(50)
    assert slider._hovered == "low" and 0 < motion.currentValue() < 1
    slider.setEnabled(False)
    assert motion.currentValue() == 0 and not changes
    assert (slider.low(), slider.high()) == (0, 1)


def test_file_drag_highlights_supported_destinations_and_clears(qtbot, monkeypatch):
    from strange_uta_game.frontend.editor.timing_interface import EditorInterface

    monkeypatch.setattr(EditorInterface, "_init_keysound", lambda self: None)
    editor = EditorInterface()
    qtbot.addWidget(editor)
    editor.show()
    drops = []
    monkeypatch.setattr(editor._file_loader, "handle_drop", drops.append)
    highlights = (editor._audio_drop, editor._lyrics_drop)
    for files, targets in (
        (["test.pdf"], (False, False)),
        (["song.wav"], (True, False)),
        (["song.lrc"], (False, True)),
        (["song.mp4", "song.srt"], (True, True)),
        (["song.sug"], (True, True)),
    ):
        data = QMimeData()
        data.setUrls([QUrl.fromLocalFile(name) for name in files])
        args = (
            Qt.DropAction.CopyAction,
            data,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
        event = QDragEnterEvent(QPoint(20, 20), *args)
        editor.dragEnterEvent(event)
        assert event.isAccepted() == any(targets)
        assert tuple(mark.isVisible() for mark in highlights) == targets
        for mark in highlights:
            if mark.isVisible():
                mark._motion.setCurrentTime(mark._motion.duration())
        if files == ["song.sug"]:
            editor.dropEvent(QDropEvent(QPointF(20, 20), *args))
            assert drops == files
        else:
            editor.dragLeaveEvent(QDragLeaveEvent())
        for mark in highlights:
            mark._motion.setCurrentTime(0)
            assert mark.isHidden()
