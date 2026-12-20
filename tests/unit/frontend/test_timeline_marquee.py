"""Ctrl+左键框选（橡皮筋多选把手）交互测试。

覆盖：拖动中只预览/松手提交、加选、零高度选框可见、与 pan/seek/把手拖拽/
交界拖拽互斥、Ctrl+单击（含边缘抖动）、声谱 gutter、双谱两 lane、失活/清理、
自动滚动与滚轮冻结、失联 release 的脏状态防御。
"""

from __future__ import annotations

import pytest
from PyQt6.QtCore import QEvent, QPointF, QSize, Qt
from PyQt6.QtGui import QImage, QMouseEvent, QPainter, QResizeEvent

from strange_uta_game.frontend.editor import trackpad
from strange_uta_game.frontend.editor.timing.timeline_widget import WaveformDisplay

from ._wheel import pinch_event, wheel_event


class _MouseEvent:
    """模拟 QMouseEvent 的最小接口。

    release 事件按真实 Qt 语义传 ``buttons=NoButton``（button 仍是 LeftButton）。
    """

    def __init__(self, x: float, y: float, *, ctrl: bool = False,
                 buttons: Qt.MouseButton | None = None,
                 button: Qt.MouseButton = Qt.MouseButton.LeftButton):
        self._x = x
        self._y = y
        self._ctrl = ctrl
        self._buttons = (
            Qt.MouseButton.LeftButton if buttons is None else buttons
        )
        self._button = button
        self.accepted = False

    def position(self) -> QPointF:
        return QPointF(self._x, self._y)

    def globalPosition(self) -> QPointF:  # noqa: N802 - 模拟 Qt 事件接口
        return QPointF(self._x, self._y)

    def button(self) -> Qt.MouseButton:
        return self._button

    def buttons(self) -> Qt.MouseButton:
        return self._buttons

    def modifiers(self) -> Qt.KeyboardModifier:
        if self._ctrl:
            return Qt.KeyboardModifier.ControlModifier
        return Qt.KeyboardModifier.NoModifier

    def accept(self) -> None:
        self.accepted = True

    def ignore(self) -> None:
        pass


def _display(*, width: int = 1000, height: int = 120) -> WaveformDisplay:
    display = WaveformDisplay()
    display.resize(width, height)
    display.set_duration(10_000)
    display.set_zoom(1.0)
    return display


def _render(display: WaveformDisplay) -> None:
    """走真实静态层渲染路径，按当前可见窗/频率轴 gutter 重建 _hit_boxes。"""
    w, h = display.width(), display.height()
    visible_start = display._visible_start_ms()
    visible_duration = display._visible_duration_ms()
    display._render_static_layer(
        w, h, visible_start, visible_start + visible_duration, visible_duration
    )


def _release(x: float, y: float, *, ctrl: bool = True) -> _MouseEvent:
    return _MouseEvent(x, y, ctrl=ctrl, buttons=Qt.MouseButton.NoButton)


def _tags() -> list[tuple]:
    return [
        (1000, "a", 0, 0, 0, False, None),
        (2000, "b", 0, 1, 0, False, None),
        (3000, "c", 0, 2, 0, False, None),
    ]


H0, H1, H2 = (0, 0, 0, False), (0, 1, 0, False), (0, 2, 0, False)


# ── 基本语义：拖动中只预览，松手提交 ────────────────────────────────


def test_ctrl_drag_previews_then_commits_on_release(qapp):
    display = _display()
    display.set_time_tags(_tags())
    _render(display)

    display.mousePressEvent(_MouseEvent(150, 60, ctrl=True))
    display.mouseMoveEvent(_MouseEvent(250, 60, ctrl=True))

    # 拖动中选中集不变（避免逐帧重建静态层），但预览命中已是 {H1}
    assert display._selected_handles == set()
    assert display._handles_in_marquee(display._marquee_rect()) == {H1}
    assert display._marquee_moved is True

    display.mouseReleaseEvent(_release(250, 60))

    assert display._selected_handles == {H1}
    assert display._marquee_active is False


def test_ctrl_drag_is_additive(qapp):
    display = _display()
    display.set_time_tags(_tags())
    display._selected_handles = {H0}
    _render(display)

    display.mousePressEvent(_MouseEvent(250, 60, ctrl=True))
    display.mouseMoveEvent(_MouseEvent(350, 60, ctrl=True))
    display.mouseReleaseEvent(_release(350, 60))

    assert display._selected_handles == {H0, H2}


def test_ctrl_drag_does_not_pan_seek_or_commit(qapp):
    display = _display()
    display.set_zoom(4.0)
    display.set_scroll_position(0.5)
    seeks, commits, scrolls = [], [], []
    display.seek_requested.connect(seeks.append)
    display.tags_drag_committed.connect(lambda hs, d: commits.append((hs, d)))
    display.scroll_position_changed.connect(scrolls.append)
    before = display._scroll_position

    display.mousePressEvent(_MouseEvent(450, 60, ctrl=True))
    display.mouseMoveEvent(_MouseEvent(200, 60, ctrl=True))
    display.mouseReleaseEvent(_release(200, 60))

    assert display._scroll_position == before
    assert display._is_panning is False
    assert seeks == [] and commits == [] and scrolls == []


def test_ctrl_drag_reverse_selects_range(qapp):
    display = _display()
    display.set_time_tags(_tags())
    _render(display)

    display.mousePressEvent(_MouseEvent(350, 60, ctrl=True))
    display.mouseMoveEvent(_MouseEvent(150, 60, ctrl=True))
    display.mouseReleaseEvent(_release(150, 60))

    assert display._selected_handles == {H1, H2}


def test_ctrl_drag_covering_only_start_handle_toggles_it(qapp):
    """轻微抖动（≤8px）且框内没有新增把手 → 视为 Ctrl+单击的切换（取消选中）。"""
    display = _display()
    display.set_time_tags(_tags())
    display._selected_handles = {H0}
    _render(display)

    display.mousePressEvent(_MouseEvent(100, 60, ctrl=True))
    display.mouseMoveEvent(_MouseEvent(106, 60, ctrl=True))
    display.mouseReleaseEvent(_release(106, 60))

    assert display._selected_handles == set()


def test_ctrl_large_drag_over_only_selected_handle_keeps_selection(qapp):
    """大拖动即使只框住起手把手，也不能被误判成 Ctrl+单击而取消选中。"""
    display = _display()
    display.set_time_tags(_tags())
    display._selected_handles = {H0, H1}
    _render(display)

    display.mousePressEvent(_MouseEvent(100, 60, ctrl=True))
    display.mouseMoveEvent(_MouseEvent(190, 60, ctrl=True))
    display.mouseReleaseEvent(_release(190, 60))

    assert display._selected_handles == {H0, H1}


def test_ctrl_drag_adding_keeps_pressed_selected_handle(qapp):
    display = _display()
    display.set_time_tags(_tags())
    display._selected_handles = {H0}
    _render(display)

    display.mousePressEvent(_MouseEvent(100, 60, ctrl=True))
    display.mouseMoveEvent(_MouseEvent(250, 60, ctrl=True))
    display.mouseReleaseEvent(_release(250, 60))

    assert display._selected_handles == {H0, H1}


# ── Ctrl+单击 / Ctrl+空白 ──────────────────────────────────────────


def test_ctrl_click_toggles_handle(qapp):
    display = _display()
    display.set_time_tags(_tags())
    _render(display)

    display.mousePressEvent(_MouseEvent(100, 60, ctrl=True))
    display.mouseReleaseEvent(_release(100, 60))
    assert display._selected_handles == {H0}

    display.mousePressEvent(_MouseEvent(100, 60, ctrl=True))
    display.mouseReleaseEvent(_release(100, 60))
    assert display._selected_handles == set()


def test_ctrl_click_handle_edge_drift_toggles_not_seeks(qapp):
    """按在命中带边缘 + 4px 内漂移：仍按按下命中切换，不能误 seek。"""
    display = _display()
    display.set_time_tags(_tags())
    _render(display)
    seeks = []
    display.seek_requested.connect(seeks.append)

    display.mousePressEvent(_MouseEvent(105, 60, ctrl=True))
    display.mouseMoveEvent(_MouseEvent(109, 60, ctrl=True))
    display.mouseReleaseEvent(_release(109, 60))

    assert display._selected_handles == {H0}
    assert seeks == []


def test_ctrl_click_blank_seeks_without_touching_selection(qapp):
    display = _display()
    display.set_time_tags(_tags())
    display._selected_handles = {H0}
    _render(display)
    seeks = []
    display.seek_requested.connect(seeks.append)

    display.mousePressEvent(_MouseEvent(500, 60, ctrl=True))
    display.mouseReleaseEvent(_release(500, 60))

    assert seeks == [5000]
    assert display._selected_handles == {H0}


# ── 与既有手势互斥 / 回退 ──────────────────────────────────────────


def test_plain_drag_still_pans(qapp):
    display = _display()
    display.set_zoom(4.0)
    display.set_scroll_position(0.5)

    display.mousePressEvent(_MouseEvent(500, 60))
    display.mouseMoveEvent(_MouseEvent(450, 60))

    assert display._is_panning is True
    # 可见时长 2500ms，拖 50px → 右移 125ms
    assert abs(display._scroll_position - 0.5125) < 1e-9
    assert display._marquee_active is False


def test_plain_click_blank_clears_selection(qapp):
    """空白单击 = 定位 + 清空选中：加选语义下重新框一段的入口。"""
    display = _display()
    display.set_time_tags(_tags())
    display._selected_handles = {H0, H1}
    _render(display)
    seeks = []
    display.seek_requested.connect(seeks.append)

    display.mousePressEvent(_MouseEvent(500, 60))
    display.mouseReleaseEvent(_release(500, 60, ctrl=False))

    assert seeks == [5000]
    assert display._selected_handles == set()


# ── 按下未选中把手即可直接拖拽（1px 起手阈值） ─────────────────────


def test_press_unselected_handle_drags_in_one_gesture(qapp):
    """按下未选中的把手，越过起手阈值即直接拖拽：一次手势完成选中 + 提交。"""
    display = _display()
    display.set_time_tags(_tags())
    _render(display)
    commits, seeks, clicks = [], [], []
    display.tags_drag_committed.connect(lambda hs, d: commits.append((hs, d)))
    display.seek_requested.connect(seeks.append)
    display.tag_clicked.connect(lambda *a: clicks.append(a))

    display.mousePressEvent(_MouseEvent(200, 60))
    display.mouseMoveEvent(_MouseEvent(300, 60))

    assert display._is_dragging_tags is True
    # 拖拽起点才补选中，且只选中被按下的把手
    assert display._selected_handles == {H1}

    display.mouseReleaseEvent(_release(300, 60, ctrl=False))

    # 可见窗 10000ms / 1000px：拖动 100px → +1000ms，只提交被按下的把手
    assert commits == [([H1], 1000)]
    assert seeks == []
    assert clicks == []          # 拖拽不触发单击（preview 同步走提交槽）
    assert display._is_dragging_tags is False


def test_press_unselected_handle_below_threshold_is_click(qapp):
    """位移不超过 1px 起手阈值 → 仍是单击：选中 + seek + preview 同步。"""
    display = _display()
    display.set_time_tags(_tags())
    _render(display)
    commits, seeks, clicks = [], [], []
    display.tags_drag_committed.connect(lambda hs, d: commits.append((hs, d)))
    display.seek_requested.connect(seeks.append)
    display.tag_clicked.connect(lambda *a: clicks.append(a))

    display.mousePressEvent(_MouseEvent(200, 60))
    display.mouseMoveEvent(_MouseEvent(201.0, 60))   # 恰好 1px：未超过阈值
    assert display._is_dragging_tags is False

    display.mouseReleaseEvent(_release(201.0, 60, ctrl=False))

    assert commits == []
    assert seeks == [2000]
    assert clicks == [(0, 1, 0, False)]
    assert display._selected_handles == {H1}


def test_press_unselected_handle_just_over_threshold_drags(qapp):
    """1.5px（刚过 1px 阈值）按 10ms/px 换算 → 15ms，走拖拽提交。"""
    display = _display()
    display.set_time_tags(_tags())
    _render(display)
    commits = []
    display.tags_drag_committed.connect(lambda hs, d: commits.append((hs, d)))

    display.mousePressEvent(_MouseEvent(200, 60))
    display.mouseMoveEvent(_MouseEvent(201.5, 60))
    assert display._is_dragging_tags is True

    display.mouseReleaseEvent(_release(201.5, 60, ctrl=False))
    assert commits == [([H1], 15)]


def test_press_unselected_handle_drag_replaces_old_selection(qapp):
    """已有别的选中集时，按下未选中把手拖动 → 只拖它一个，不带上旧选中。"""
    display = _display()
    display.set_time_tags(_tags())
    display._selected_handles = {H0}
    _render(display)
    commits = []
    display.tags_drag_committed.connect(lambda hs, d: commits.append((hs, d)))

    display.mousePressEvent(_MouseEvent(200, 60))
    display.mouseMoveEvent(_MouseEvent(250, 60))
    display.mouseReleaseEvent(_release(250, 60, ctrl=False))

    assert display._selected_handles == {H1}
    assert commits == [([H1], 500)]


def test_deep_zoom_near_click_falls_back_to_click(qapp):
    """深度缩放（50x）下越过 1px 但换算为 0ms：松手回退为单击，不丢 seek。"""
    display = _display()
    display.set_zoom(50.0)          # 可见窗 200ms / 1000px = 0.2ms/px
    display.set_time_tags([
        (50, "a", 0, 0, 0, False, None),
        (100, "b", 0, 1, 0, False, None),
        (150, "c", 0, 2, 0, False, None),
    ])
    _render(display)
    commits, seeks, clicks = [], [], []
    display.tags_drag_committed.connect(lambda hs, d: commits.append((hs, d)))
    display.seek_requested.connect(seeks.append)
    display.tag_clicked.connect(lambda *a: clicks.append(a))

    display.mousePressEvent(_MouseEvent(500, 60))   # H1 = 100ms
    display.mouseMoveEvent(_MouseEvent(502, 60))    # 2px → 0.4ms → 0ms
    assert display._is_dragging_tags is True
    assert display._drag_delta_ms == 0

    display.mouseReleaseEvent(_release(502, 60, ctrl=False))

    assert commits == []
    assert seeks == [100]
    assert clicks == [(0, 1, 0, False)]


def test_handle_deleted_after_press_aborts_gesture(qapp):
    """按下后句柄被外部刷新删除：本次手势作废，不得把 delta 提交给旧选中集。"""
    display = _display()
    display.set_time_tags(_tags())
    display._selected_handles = {H0}
    _render(display)
    commits = []
    display.tags_drag_committed.connect(lambda hs, d: commits.append((hs, d)))

    display.mousePressEvent(_MouseEvent(200, 60))   # H1（未选中）
    display.set_time_tags([
        (1000, "a", 0, 0, 0, False, None),
        (3000, "c", 0, 2, 0, False, None),
    ])                                              # H1 被删除

    display.mouseMoveEvent(_MouseEvent(300, 60))
    assert display._is_dragging_tags is False
    assert display._press_handle is None

    display.mouseReleaseEvent(_release(300, 60, ctrl=False))
    assert commits == []
    # 旧选中 H0 不受影响（回归：此前会把 delta 提交给 H0）
    assert display._selected_handles == {H0}


def test_anchor_deleted_mid_drag_commits_deterministic_order(qapp):
    """拖动中锚点被外部删除：剩余句柄按句柄序提交，顺序不随 set 迭代漂移。"""
    display = _display()
    display.set_time_tags(_tags())
    display._selected_handles = {H0, H1, H2}
    _render(display)
    commits = []
    display.tags_drag_committed.connect(lambda hs, d: commits.append((hs, d)))

    display.mousePressEvent(_MouseEvent(200, 60))   # 锚点 H1
    display.mouseMoveEvent(_MouseEvent(300, 60))    # +1000ms
    display.set_time_tags([
        (1000, "a", 0, 0, 0, False, None),
        (3000, "c", 0, 2, 0, False, None),
    ])                                              # 锚点 H1 被删除

    display.mouseReleaseEvent(_release(300, 60, ctrl=False))
    assert commits == [([H0, H2], 1000)]


def test_marquee_falls_back_to_pan_when_tag_edit_disabled(qapp):
    display = _display()
    display.set_zoom(4.0)
    display.set_scroll_position(0.5)
    display.set_tag_edit_enabled(False)

    display.mousePressEvent(_MouseEvent(500, 60, ctrl=True))
    display.mouseMoveEvent(_MouseEvent(450, 60, ctrl=True))

    assert display._is_panning is True
    assert display._marquee_active is False


def test_ctrl_press_on_handle_starts_marquee_not_tag_drag(qapp):
    display = _display()
    display.set_time_tags(_tags())
    display._selected_handles = {H0}
    _render(display)
    commits = []
    display.tags_drag_committed.connect(lambda hs, d: commits.append((hs, d)))

    display.mousePressEvent(_MouseEvent(100, 60, ctrl=True))
    display.mouseMoveEvent(_MouseEvent(300, 60, ctrl=True))

    assert display._marquee_active is True
    assert display._press_handle is None
    assert display._is_dragging_tags is False

    display.mouseReleaseEvent(_release(300, 60))
    assert commits == []


def test_ctrl_press_on_dual_boundary_starts_marquee_not_lane_resize(qapp):
    display = _display(height=240)
    display.set_display_mode("dual")
    display.resize(1000, 240)
    display.set_time_tags(_tags())
    _render(display)
    started = []
    display.lane_resize_started.connect(lambda: started.append(1))

    by = display._dual_boundary_y()
    display.mousePressEvent(_MouseEvent(500, by, ctrl=True))
    display.mouseMoveEvent(_MouseEvent(600, by + 30, ctrl=True))

    assert display._lane_dragging is False
    assert started == []
    assert display._marquee_active is True

    display.mouseReleaseEvent(_release(600, by + 30))


# ── 坐标：声谱 gutter / 双谱两 lane ─────────────────────────────────


def test_marquee_spectrum_mode_uses_gutter_coordinates(qapp):
    display = _display()
    display.set_display_mode("spectrum")
    display.resize(1000, 120)
    display.set_time_tags(_tags())
    _render(display)

    axis = display._spectrum_axis_width()
    assert axis == 50
    assert [box[0] for box in display._hit_boxes] == [95, 190, 285]

    display.mousePressEvent(_MouseEvent(95 + axis, 60, ctrl=True))
    display.mouseMoveEvent(_MouseEvent(250 + axis, 60, ctrl=True))
    display.mouseReleaseEvent(_release(250 + axis, 60))

    assert display._selected_handles == {H0, H1}


def test_marquee_selects_both_dual_lanes(qapp):
    display = _display(height=240)
    display.set_display_mode("dual")
    display.resize(1000, 240)
    display.set_time_tags(_tags())
    _render(display)
    axis = display._spectrum_axis_width()
    lanes = display._tag_lanes(240)
    y_top = int(lanes[0][1] / 2)
    y_bot = int(lanes[1][0] + lanes[1][1] / 2)

    display.mousePressEvent(_MouseEvent(95 + axis, y_top, ctrl=True))
    display.mouseMoveEvent(_MouseEvent(250 + axis, y_bot, ctrl=True))
    display.mouseReleaseEvent(_release(250 + axis, y_bot))

    assert display._selected_handles == {H0, H1}
    assert len(display._hit_boxes) == 6  # 3 tag × 2 lane


def _zoomed_tags(count: int = 25, start_ms: int = 5000) -> list[tuple]:
    return [
        (start_ms + i * 100, "x", 0, i, 0, False, None) for i in range(count)
    ]


def _zoomed_display(qapp, mode: str = "waveform") -> WaveformDisplay:
    display = _display(height=160)
    if mode != "waveform":
        display.set_display_mode(mode)
        display.resize(1000, 160)
    display.set_zoom(4.0)
    display.set_scroll_position(0.5)
    display.set_time_tags(_zoomed_tags())
    _render(display)
    return display


def test_marquee_zoomed_scrolled_selects_correct_time_range(qapp):
    """zoom=4 + scroll=0.5：框选范围必须按当前可见窗换算，而不是全曲。"""
    display = _zoomed_display(qapp)
    axis = display._spectrum_axis_width()
    visible_start = display._visible_start_ms()
    visible_duration = display._visible_duration_ms()
    plot_w = display._plot_width()
    x1, x2 = 380, 620

    # 独立期望：直接用「可见窗时间映射」算每个 handle 的屏幕 x
    expected = {
        (0, i, 0, False)
        for i in range(25)
        if x1 - 5 <= (5000 + i * 100 - visible_start) / visible_duration * plot_w <= x2 + 5
    }
    assert len(expected) == 6

    display.mousePressEvent(_MouseEvent(x1 + axis, 80, ctrl=True))
    display.mouseMoveEvent(_MouseEvent(x2 + axis, 80, ctrl=True))
    display.mouseReleaseEvent(_release(x2 + axis, 80))

    assert display._selected_handles == expected


def test_marquee_zoomed_spectrum_selects_correct_time_range(qapp):
    display = _zoomed_display(qapp, mode="spectrum")
    axis = display._spectrum_axis_width()
    visible_start = display._visible_start_ms()
    visible_duration = display._visible_duration_ms()
    plot_w = display._plot_width()
    x1, x2 = 380, 620

    expected = {
        (0, i, 0, False)
        for i in range(25)
        if x1 - 5 <= (5000 + i * 100 - visible_start) / visible_duration * plot_w <= x2 + 5
    }

    display.mousePressEvent(_MouseEvent(x1 + axis, 80, ctrl=True))
    display.mouseMoveEvent(_MouseEvent(x2 + axis, 80, ctrl=True))
    display.mouseReleaseEvent(_release(x2 + axis, 80))

    assert display._selected_handles == expected and expected


def test_marquee_freezes_viewport_in_center_playhead_mode(qapp):
    """居中播放头模式下，播放推进不能让框选的时间映射漂移。"""
    display = _display(height=160)
    display.set_zoom(4.0)
    display.set_center_playhead_mode(True)
    display.set_position(5000)
    display.set_playing(True)
    display.set_time_tags([
        (4000 + i * 100, "x", 0, i, 0, False, None) for i in range(25)
    ])
    _render(display)
    frozen_start = display._visible_start_ms()
    frozen_view = display._visible_start_ms()

    display.mousePressEvent(_MouseEvent(100, 80, ctrl=True))
    display.mouseMoveEvent(_MouseEvent(500, 80, ctrl=True))
    before = display._handles_in_marquee(display._marquee_rect())

    display.set_position(5500)  # 播放推进：居中视窗本来会跟着滚

    assert display._visible_start_ms() == frozen_view
    assert display._handles_in_marquee(display._marquee_rect()) == before
    assert before

    display.mouseReleaseEvent(_release(500, 80))
    display.set_playing(False)
    assert display._selected_handles == before
    assert display._visible_start_ms() != frozen_start


# ── 绘制：零高度选框必须有反馈 ─────────────────────────────────────


def _grab_overlay(display: WaveformDisplay) -> QImage:
    """直接画框选动态层（不经过 QWidget.render，避免测试退出期 Qt 资源纠缠）。"""
    image = QImage(display.width(), display.height(),
                   QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(0)
    painter = QPainter(image)
    try:
        display._draw_marquee(painter, display.width(), display.height())
    finally:
        painter.end()
    return image


def test_horizontal_marquee_draws_overlay(qapp):
    """纯水平拖动（起止 y 相同）的高度为 0，仍必须画出选框。"""
    display = _display()
    display.set_time_tags(_tags())
    _render(display)

    display.mousePressEvent(_MouseEvent(150, 60, ctrl=True))
    display.mouseMoveEvent(_MouseEvent(180, 60, ctrl=True))
    overlay = _grab_overlay(display)

    assert any(
        overlay.pixelColor(x, y).alpha() > 0
        for x in range(152, 179)
        for y in range(57, 64)
    )
    assert display._selected_handles == set()

    display.mouseReleaseEvent(_release(180, 60))


def test_vertical_marquee_draws_overlay(qapp):
    display = _display()
    display.set_time_tags(_tags())
    _render(display)

    display.mousePressEvent(_MouseEvent(250, 20, ctrl=True))
    display.mouseMoveEvent(_MouseEvent(250, 100, ctrl=True))
    overlay = _grab_overlay(display)

    assert any(
        overlay.pixelColor(x, y).alpha() > 0
        for x in range(247, 254)
        for y in range(22, 99)
    )

    display.mouseReleaseEvent(_release(250, 100))


# ── 视窗冻结 / 清理 / 脏状态防御 ───────────────────────────────────


def test_marquee_freezes_auto_scroll(qapp):
    display = _display()
    display.set_zoom(4.0)
    display.set_scroll_position(0.5)
    display.set_time_tags([
        (6000, "a", 0, 0, 0, False, None),
        (7000, "b", 0, 1, 0, False, None),
    ])
    _render(display)
    display.set_playing(True)
    before = display._scroll_position

    display.mousePressEvent(_MouseEvent(380, 60, ctrl=True))
    display.mouseMoveEvent(_MouseEvent(450, 60, ctrl=True))
    display.set_position(9000)  # 播放头跑出视窗：框选期间不得自动滚动

    assert display._scroll_position == before
    assert display._current_ms == 9000
    assert display._marquee_active is True

    display.mouseReleaseEvent(_release(450, 60))
    display.set_playing(False)


def test_marquee_ignores_wheel(qapp):
    display = _display()
    display.set_zoom(4.0)
    display.set_scroll_position(0.5)
    display.mousePressEvent(_MouseEvent(450, 60, ctrl=True))
    display.mouseMoveEvent(_MouseEvent(200, 60, ctrl=True))

    event = wheel_event(
        angle=(0, 120), modifiers=Qt.KeyboardModifier.ControlModifier, x=500.0
    )
    display.wheelEvent(event)

    assert not event.isAccepted()
    assert display._zoom_factor == 4.0
    assert display._scroll_position == 0.5

    display.mouseReleaseEvent(_release(200, 60))


@pytest.mark.parametrize("marquee", [True, False], ids=["marquee", "tag-drag"])
def test_trackpad_cannot_move_the_view_during_selection(qapp, monkeypatch, marquee):
    monkeypatch.setattr(trackpad, "IS_MACOS", True)
    display = _display()
    display.set_time_tags(_tags())
    display.set_zoom(2.0)
    display.set_scroll_position(0.1)
    _render(display)
    # 2000ms 的把手位于 x=200，按 Ctrl 拖动框选，不按则拖动把手。
    display.mousePressEvent(_MouseEvent(200, 60, ctrl=marquee))
    display.mouseMoveEvent(_MouseEvent(300, 60, ctrl=marquee))
    if marquee:
        assert display._marquee_active
    else:
        assert display._is_dragging_tags

    display.wheelEvent(wheel_event(pixels=(-40, 0)))
    qapp.sendEvent(display, pinch_event(display, 0.25))
    assert display._zoom_factor == 2.0
    assert display._scroll_position == 0.1
    display.mouseReleaseEvent(_release(300, 60, ctrl=marquee))

def test_resize_cancels_marquee(qapp):
    display = _display()
    display.mousePressEvent(_MouseEvent(150, 60, ctrl=True))
    display.mouseMoveEvent(_MouseEvent(250, 60, ctrl=True))
    assert display._marquee_active is True

    # 未显示的控件 resize 事件可能延迟派发，这里直接走 resizeEvent
    display.resize(900, 120)
    display.resizeEvent(QResizeEvent(QSize(900, 120), QSize(1000, 120)))

    assert display._marquee_active is False
    display.mouseReleaseEvent(_release(250, 60))


@pytest.mark.parametrize("mutate", [
    lambda d: d.clear_tag_selection(),
    lambda d: d.clear_audio_data(),
    lambda d: d.set_duration(20_000),
    lambda d: d.set_tag_edit_enabled(False),
])
def test_mid_marquee_cleanup_resets_state(qapp, mutate):
    display = _display()
    display.set_time_tags(_tags())
    _render(display)
    seeks = []
    display.seek_requested.connect(seeks.append)

    display.mousePressEvent(_MouseEvent(150, 60, ctrl=True))
    display.mouseMoveEvent(_MouseEvent(250, 60, ctrl=True))
    mutate(display)

    assert display._marquee_active is False
    display.mouseReleaseEvent(_release(250, 60))
    assert seeks == []


def test_window_deactivate_then_release_does_not_seek(qapp):
    display = _display()
    display.set_time_tags(_tags())
    _render(display)
    seeks = []
    display.seek_requested.connect(seeks.append)

    display.mousePressEvent(_MouseEvent(150, 60, ctrl=True))
    display.mouseMoveEvent(_MouseEvent(250, 60, ctrl=True))
    display.event(QEvent(QEvent.Type.WindowDeactivate))

    assert display._marquee_active is False
    display.mouseReleaseEvent(_release(250, 60))
    assert seeks == []


def test_lost_release_resets_on_buttonless_move(qapp):
    display = _display()
    display.set_time_tags(_tags())
    _render(display)

    display.mousePressEvent(_MouseEvent(150, 60, ctrl=True))
    display.mouseMoveEvent(_MouseEvent(250, 60, ctrl=True))
    display.mouseMoveEvent(
        _MouseEvent(260, 60, ctrl=True, buttons=Qt.MouseButton.NoButton)
    )

    assert display._marquee_active is False
    assert display._marquee_start is None


def test_new_plain_press_clears_stale_marquee_and_press_handle(qapp):
    """失联 release 残留的旧锚点不得让下一次空白拖动提交错误 delta。"""
    display = _display()
    display.set_time_tags(_tags())
    _render(display)
    commits = []
    display.tags_drag_committed.connect(lambda hs, d: commits.append((hs, d)))
    display._marquee_active = True
    display._marquee_start = QPointF(150, 60)
    display._marquee_current = QPointF(250, 60)
    display._marquee_moved = True
    display._press_handle = H1

    display.mousePressEvent(_MouseEvent(500, 60))
    display.mouseMoveEvent(_MouseEvent(540, 60))
    display.mouseReleaseEvent(_release(540, 60, ctrl=False))

    assert display._marquee_active is False
    assert display._press_handle is None
    assert commits == []


def test_ctrl_press_clears_stale_lane_drag(qapp):
    display = _display()
    display.set_time_tags(_tags())
    _render(display)
    finished = []
    display.lane_resize_finished.connect(finished.append)
    display._lane_dragging = True
    display._lane_press_global_y = 100

    display.mousePressEvent(_MouseEvent(150, 60, ctrl=True))
    display.mouseMoveEvent(_MouseEvent(250, 60, ctrl=True))
    display.mouseReleaseEvent(_release(250, 60))

    assert finished == []
    assert display._marquee_active is False


def test_set_time_tags_mid_marquee_drops_removed_handle(qapp):
    display = _display()
    display.set_time_tags(_tags())
    _render(display)

    display.mousePressEvent(_MouseEvent(150, 60, ctrl=True))
    display.mouseMoveEvent(_MouseEvent(250, 60, ctrl=True))
    # 外部刷新：H1 在框选过程中被删除，剩余标签位置也整体前移
    display.set_time_tags([
        (1000, "a", 0, 0, 0, False, None),
        (3000, "c", 0, 2, 0, False, None),
    ])
    display.mouseReleaseEvent(_release(250, 60))

    assert H1 not in display._selected_handles
    assert display._marquee_active is False


def test_marquee_without_render_uses_model_candidates(qapp):
    """未重绘也按模型现算把手（成员不依赖可能过期的 _hit_boxes）。"""
    display = _display()
    display.set_time_tags(_tags())

    display.mousePressEvent(_MouseEvent(150, 60, ctrl=True))
    display.mouseMoveEvent(_MouseEvent(250, 60, ctrl=True))
    display.mouseReleaseEvent(_release(250, 60))

    assert display._hit_boxes == []
    assert display._selected_handles == {H1}


def test_marquee_candidates_match_drawn_handles_at_fractional_zoom(qapp):
    """小数 zoom + 非零 scroll 下，框选候选必须与绘制/可点击把手逐个一致。

    绘制路径若用 ``end - start`` 反推时长，浮点误差会在整数 x 边界差 1px，
    密度门控相位翻转，导致框选集与画面上的把手错位（回归防护）。
    """
    display = _display(height=160)
    display.set_duration(300_000)
    display.set_zoom(4.5)
    display.set_scroll_position(0.5)
    display.set_time_tags([
        (i * 500, "x", 0, i, 0, False, None) for i in range(600)
    ])
    _render(display)
    drawn = sorted((box[1], box[3]) for box in display._hit_boxes)
    assert 0 < len(drawn) < 600, "密度门控应生效，确保本用例有判别力"

    display.mousePressEvent(_MouseEvent(0, 80, ctrl=True))
    display.mouseMoveEvent(_MouseEvent(1000, 80, ctrl=True))

    assert sorted(display._marquee_candidates) == drawn
    display.mouseReleaseEvent(_release(1000, 80))
    assert display._selected_handles == {handle for handle, _cy in drawn}


def test_marquee_after_view_change_without_repaint_sees_new_handles(qapp):
    """滚到新视窗但尚未重绘时，框选仍应命中新进入可见窗的把手。"""
    display = _display(height=160)
    display.set_zoom(4.0)
    display.set_time_tags(_zoomed_tags())
    _render(display)  # 视窗 [0, 2500]：5000ms 起的标签全部不可见
    assert display._hit_boxes == []

    display.set_scroll_position(0.5)  # 视窗变为 [5000, 7500]，但不触发重绘
    assert display._hit_boxes == []

    display.mousePressEvent(_MouseEvent(0, 80, ctrl=True))
    display.mouseMoveEvent(_MouseEvent(1000, 80, ctrl=True))
    display.mouseReleaseEvent(_release(1000, 80))

    assert display._selected_handles == {(0, i, 0, False) for i in range(25)}


def test_marquee_with_no_tags_does_not_crash(qapp):
    display = _display()
    display.set_time_tags([])
    _render(display)

    display.mousePressEvent(_MouseEvent(150, 60, ctrl=True))
    display.mouseMoveEvent(_MouseEvent(250, 60, ctrl=True))
    display.mouseReleaseEvent(_release(250, 60))

    assert display._selected_handles == set()


# ── 真实 QMouseEvent 分发 ─────────────────────────────────────────


def test_real_qmouseevent_press_is_accepted_and_selects(qapp):
    display = _display()
    display.set_time_tags(_tags())
    _render(display)

    def _qmouse(kind, x, y, *, button, buttons, ctrl=True):
        modifiers = (
            Qt.KeyboardModifier.ControlModifier
            if ctrl else Qt.KeyboardModifier.NoModifier
        )
        return QMouseEvent(
            kind, QPointF(x, y), QPointF(x + 500, y + 300),
            button, buttons, modifiers,
        )

    press = _qmouse(
        QEvent.Type.MouseButtonPress, 150, 60,
        button=Qt.MouseButton.LeftButton, buttons=Qt.MouseButton.LeftButton,
    )
    press.setAccepted(False)
    display.mousePressEvent(press)
    assert press.isAccepted()
    assert display._marquee_active is True

    display.mouseMoveEvent(_qmouse(
        QEvent.Type.MouseMove, 250, 60,
        button=Qt.MouseButton.NoButton, buttons=Qt.MouseButton.LeftButton,
    ))
    display.mouseReleaseEvent(_qmouse(
        QEvent.Type.MouseButtonRelease, 250, 60,
        button=Qt.MouseButton.LeftButton, buttons=Qt.MouseButton.NoButton,
    ))

    assert display._marquee_active is False
    assert display._selected_handles == {H1}


# ── 标签布局优化与原行为一致 ───────────────────────────────────────


def _lbl(a, b, handle):
    return (a, b, type("T", (), {"handle": handle})(), None, "x")


def test_label_layout_selected_and_greedy_still_correct():
    selected = {(9, 9, 9, False)}
    labels = [
        _lbl(0, 30, (0, 0, 0, False)),
        _lbl(20, 50, (0, 1, 0, False)),
        _lbl(40, 60, (9, 9, 9, False)),   # 选中，无条件保留
        _lbl(61, 90, (0, 2, 0, False)),
        _lbl(65, 95, (0, 3, 0, False)),   # 与上一条重叠 → 丢弃
    ]
    view = type("V", (), {"_selected_handles": selected})()
    drawn = [it[2].handle for it in
             WaveformDisplay._resolve_label_layout(view, labels)]
    assert (0, 0, 0, False) in drawn
    assert (9, 9, 9, False) in drawn
    assert (0, 2, 0, False) in drawn
    assert (0, 3, 0, False) not in drawn


def test_label_layout_many_selected_is_correct_and_fast():
    view = type("V", (), {"_selected_handles": set()})()
    labels = []
    for i in range(100):
        handle = (0, i, 0, False)
        view._selected_handles.add(handle)
        labels.append(_lbl(i * 10, i * 10 + 8, handle))
    for i in range(300):
        labels.append(_lbl(i * 10 + 5, i * 10 + 12, (1, i, 0, False)))

    drawn = WaveformDisplay._resolve_label_layout(view, labels)
    drawn_handles = {it[2].handle for it in drawn}

    # 选中（未超过优先上限）全部保留
    assert all((0, i, 0, False) in drawn_handles for i in range(100))
    # 与选中区间重叠的未选中标签不应被绘制
    assert not any((1, i, 0, False) in drawn_handles for i in range(100))


def test_label_layout_selected_priority_is_capped():
    """选中数超过优先上限时退回贪心，避免上千个标签无条件绘制拖垮帧率。"""
    view = type("V", (), {"_selected_handles": set()})()
    labels = []
    for i in range(300):
        handle = (0, i, 0, False)
        view._selected_handles.add(handle)
        labels.append(_lbl(i * 2, i * 2 + 18, handle))

    drawn = WaveformDisplay._resolve_label_layout(view, labels)
    drawn_handles = {it[2].handle for it in drawn}

    # 前 N 个仍获得优先名额
    limit = WaveformDisplay._MAX_SELECTED_LABEL_PRIORITY
    assert all((0, i, 0, False) in drawn_handles for i in range(limit))
    # 密集重叠的剩余选中标签被防重叠规则丢弃
    assert len(drawn_handles) < 300
