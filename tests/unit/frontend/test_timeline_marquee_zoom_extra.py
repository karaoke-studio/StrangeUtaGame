"""Ctrl+左键框选的缩放/滚动/多模式坐标链路补强测试。

与 ``test_timeline_marquee.py`` 互补：这里用参数化矩阵覆盖 zoom=1/4/50 ×
scroll=最小/最大 × waveform/spectrum/dual，并以「可见窗时间 → 绘图区 x」的
独立公式断言提交后的选中集；另覆盖 zoom 下框选后拖动提交、1px/边界框选、
频率轴 gutter 起手、控件外 release、居中播放头冻结，以及高 DPI 下逻辑
坐标一致性。

期望值全部由测试内独立公式计算（不调用 ``_handle_plot_x``）；控件走真实的
``_render_static_layer`` 静态层渲染与真实鼠标事件入口。
"""

from __future__ import annotations

import pytest
from PyQt6.QtCore import QPointF, Qt

from strange_uta_game.frontend.editor.timing.timeline_widget import WaveformDisplay

_DURATION_MS = 10_000
_WIDTH = 1000
_AXIS_W = 50  # 声谱/双谱频率轴 gutter 宽度（px）
_HIT_HALF_W = 5  # 把手点击命中半宽：框选横向容差与点击一致
_ZOOM_STEP_MS = {1.0: 300.0, 4.0: 100.0, 50.0: 10.0}
_MODE_HEIGHT = {"waveform": 160, "spectrum": 160, "dual": 240}


class _MouseEvent:
    """模拟 QMouseEvent 的最小接口（沿用 test_timeline_marquee 的写法）。

    release 事件按真实 Qt 语义传 ``buttons=NoButton``（button 仍是 LeftButton）。
    """

    def __init__(
        self,
        x: float,
        y: float,
        *,
        ctrl: bool = False,
        buttons: Qt.MouseButton | None = None,
        button: Qt.MouseButton = Qt.MouseButton.LeftButton,
    ):
        self._x = x
        self._y = y
        self._ctrl = ctrl
        self._buttons = Qt.MouseButton.LeftButton if buttons is None else buttons
        self._button = button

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
        pass

    def ignore(self) -> None:
        pass


def _release(x: float, y: float, *, ctrl: bool = True) -> _MouseEvent:
    return _MouseEvent(x, y, ctrl=ctrl, buttons=Qt.MouseButton.NoButton)


def _render(display: WaveformDisplay) -> None:
    """走真实静态层渲染路径，按当前可见窗/频率轴 gutter 重建 _hit_boxes。"""
    w, h = display.width(), display.height()
    visible_start = display._visible_start_ms()
    visible_duration = display._visible_duration_ms()
    display._render_static_layer(
        w, h, visible_start, visible_start + visible_duration, visible_duration
    )


def _make_display(
    mode: str, zoom: float, scroll: float, tags: list[tuple]
) -> WaveformDisplay:
    height = _MODE_HEIGHT[mode]
    display = WaveformDisplay()
    display.resize(_WIDTH, height)
    display.set_duration(_DURATION_MS)
    display.set_zoom(1.0)
    if mode != "waveform":
        display.set_display_mode(mode)
    display.resize(_WIDTH, height)
    display.set_zoom(zoom)
    display.set_scroll_position(scroll)
    display.set_time_tags(tags)
    _render(display)
    return display


def _tag_rows(step_ms: float) -> list[tuple]:
    """整曲均匀分布的标签：屏幕间距随 zoom 变化，但始终大于密度门控阈值。"""
    step = int(step_ms)
    return [
        (ts, "x", 0, idx, 0, False, None)
        for idx, ts in enumerate(range(0, _DURATION_MS + 1, step))
    ]


def _plot_x(
    ts: float, visible_start: float, visible_duration: float, plot_width: int
) -> int:
    """独立时间→绘图区 x 换算（整数截断，与静态层绘制口径一致）。"""
    return int((ts - visible_start) / visible_duration * plot_width)


def _expected_handles(
    tags: list[tuple],
    *,
    visible_start: float,
    visible_duration: float,
    plot_width: int,
    left: float,
    right: float,
) -> set:
    """按可见窗映射独立计算框选应命中的句柄集合。

    窗外标签与静态层一致地不绘制/不可命中；横向容差取点击命中半宽
    ``_HIT_HALF_W``（语义规范，非调用被测方法）。
    """
    result = set()
    for ts, _text, line, char, cp, is_end, _ruby in tags:
        if not (visible_start <= ts <= visible_start + visible_duration):
            continue
        x = _plot_x(ts, visible_start, visible_duration, plot_width)
        if left - _HIT_HALF_W <= x <= right + _HIT_HALF_W:
            result.add((line, char, cp, is_end))
    return result


def _marquee_y_span(mode: str) -> tuple[float, float]:
    height = _MODE_HEIGHT[mode]
    if mode == "dual":
        return 40.0, height - 40.0
    return 20.0, height - 20.0


def _drag_marquee(
    display: WaveformDisplay, x1: float, y1: float, x2: float, y2: float
) -> None:
    display.mousePressEvent(_MouseEvent(x1, y1, ctrl=True))
    display.mouseMoveEvent(_MouseEvent(x2, y2, ctrl=True))
    display.mouseReleaseEvent(_release(x2, y2, ctrl=True))


# ── 1. zoom × scroll × mode 的可见窗映射 ───────────────────────────


@pytest.mark.parametrize("mode", ["waveform", "spectrum", "dual"])
@pytest.mark.parametrize("zoom", [1.0, 4.0, 50.0], ids=["zoom1", "zoom4", "zoom50"])
@pytest.mark.parametrize("scroll", [0.0, 1.0], ids=["scrollMin", "scrollMax"])
def test_selection_matches_visible_window_mapping(qapp, mode, zoom, scroll):
    """框选结果必须等于按当前可见窗映射独立算出的句柄集合（正反双向）。"""
    tags = _tag_rows(_ZOOM_STEP_MS[zoom])
    display = _make_display(mode, zoom, scroll, tags)

    expected_axis = _AXIS_W if mode in ("spectrum", "dual") else 0
    assert display._spectrum_axis_width() == expected_axis
    assert display._plot_width() == _WIDTH - expected_axis

    expected_duration = _DURATION_MS / zoom
    expected_start = 0.0 if scroll == 0.0 else max(0.0, 1.0 - 1.0 / zoom) * _DURATION_MS
    assert display._visible_duration_ms() == pytest.approx(expected_duration)
    assert display._visible_start_ms() == pytest.approx(expected_start)

    plot_w = display._plot_width()
    axis = expected_axis
    left, right = int(plot_w * 0.4), int(plot_w * 0.6)
    expected = _expected_handles(
        tags,
        visible_start=expected_start,
        visible_duration=expected_duration,
        plot_width=plot_w,
        left=left,
        right=right,
    )
    rendered = {box[1] for box in display._hit_boxes}
    assert expected, "选区间应至少命中一个把手才有判别力"
    assert expected <= rendered

    y1, y2 = _marquee_y_span(mode)
    x1, x2 = left + axis, right + axis

    display.mousePressEvent(_MouseEvent(x1, y1, ctrl=True))
    display.mouseMoveEvent(_MouseEvent(x2, y2, ctrl=True))
    assert display._handles_in_marquee(display._marquee_rect()) == expected
    display.mouseReleaseEvent(_release(x2, y2, ctrl=True))
    assert display._selected_handles == expected

    # 反向拖动：同一屏幕区间从右向左，提交结果必须一致
    display.clear_tag_selection()
    _render(display)
    assert display._selected_handles == set()

    display.mousePressEvent(_MouseEvent(x2, y2, ctrl=True))
    display.mouseMoveEvent(_MouseEvent(x1, y1, ctrl=True))
    display.mouseReleaseEvent(_release(x1, y1, ctrl=True))
    assert display._selected_handles == expected


# ── 2. zoom 下框选后拖动提交 ───────────────────────────────────────


def test_marquee_selection_feeds_tag_drag_commit(qapp):
    """框选出的把手集合能原样作为 tags_drag_committed 的 handles（锚点居首）。"""
    tags = _tag_rows(100)
    display = _make_display("waveform", 4.0, 1.0, tags)
    assert display._visible_start_ms() == pytest.approx(7500.0)
    assert display._visible_duration_ms() == pytest.approx(2500.0)
    expected = _expected_handles(
        tags,
        visible_start=7500.0,
        visible_duration=2500.0,
        plot_width=1000,
        left=400,
        right=600,
    )
    _drag_marquee(display, 400, 20, 600, 140)
    assert display._selected_handles == expected
    assert len(expected) > 1  # 跨多个把手才有意义

    handle_ts = {
        (line, char, cp, is_end): ts
        for ts, _text, line, char, cp, is_end, _ruby in tags
    }
    anchor = sorted(expected)[0]
    # 独立换算：可见窗 [7500, 10000] 映射到 1000px 绘图区
    anchor_x = _plot_x(handle_ts[anchor], 7500.0, 2500.0, 1000)
    drag_px = 80
    expected_delta = int(round(drag_px / 1000 * 2500.0))
    commits = []
    display.tags_drag_committed.connect(
        lambda handles, delta: commits.append((handles, delta))
    )

    display.mousePressEvent(_MouseEvent(anchor_x, 80, ctrl=False))
    display.mouseMoveEvent(_MouseEvent(anchor_x + drag_px, 80, ctrl=False))
    assert display._is_dragging_tags is True
    display.mouseReleaseEvent(_release(anchor_x + drag_px, 80, ctrl=False))

    assert len(commits) == 1
    handles, delta = commits[0]
    assert set(handles) == expected
    assert len(handles) == len(expected)
    assert handles[0] == anchor
    assert delta == expected_delta


def test_zoom_marquee_is_additive_to_offscreen_selection(qapp):
    """zoom+scroll 下框选是加选：可见窗外已选中的把手不会因框选被丢弃。"""
    tags = _tag_rows(100)
    display = _make_display("waveform", 4.0, 1.0, tags)
    outside = (0, 10, 0, False)  # ts=1000，在可见窗 [7500, 10000] 之外
    display._selected_handles = {outside}
    _render(display)

    expected_hits = _expected_handles(
        tags,
        visible_start=7500.0,
        visible_duration=2500.0,
        plot_width=1000,
        left=400,
        right=600,
    )
    assert expected_hits and outside not in expected_hits

    _drag_marquee(display, 400, 20, 600, 140)
    assert display._selected_handles == expected_hits | {outside}


# ── 3. 边界：1px / 把手外侧 / gutter / 控件外 release ──────────────
def test_zoom50_one_pixel_frame_selects_exactly_one_handle(qapp):
    """zoom=50 下 1px 宽框选（靠竖直位移越过起手阈值）只命中目标把手。"""
    tags = _tag_rows(_ZOOM_STEP_MS[50.0])
    display = _make_display("waveform", 50.0, 0.5, tags)
    visible_start = display._visible_start_ms()
    visible_duration = display._visible_duration_ms()
    plot_w = display._plot_width()
    assert visible_start == pytest.approx(5000.0)
    assert visible_duration == pytest.approx(200.0)
    assert plot_w == 1000

    visible = [
        (
            ts,
            (line, char, cp, is_end),
            _plot_x(ts, visible_start, visible_duration, plot_w),
        )
        for ts, _text, line, char, cp, is_end, _ruby in tags
        if visible_start <= ts <= visible_start + visible_duration
    ]
    _ts, handle, hx = min(visible, key=lambda item: abs(item[2] - plot_w // 2))
    assert 0 < hx < plot_w, "目标把手不能贴绘图区边缘，否则 1px 框选会被裁剪"

    expected = _expected_handles(
        tags,
        visible_start=visible_start,
        visible_duration=visible_duration,
        plot_width=plot_w,
        left=hx,
        right=hx + 1,
    )
    assert expected == {handle}

    display.mousePressEvent(_MouseEvent(hx, 60, ctrl=True))
    display.mouseMoveEvent(_MouseEvent(hx + 1, 120, ctrl=True))
    rect = display._marquee_rect()
    assert rect is not None
    assert rect.width() == pytest.approx(1.0)
    assert rect.height() > 0
    display.mouseReleaseEvent(_release(hx + 1, 120, ctrl=True))

    assert display._selected_handles == {handle}


def test_zoom50_one_pixel_frame_between_handles_selects_nothing(qapp):
    """zoom=50 下 1px 框选落在两个把手正中间：不得因容差误选相邻把手。"""
    tags = _tag_rows(_ZOOM_STEP_MS[50.0])
    display = _make_display("waveform", 50.0, 0.5, tags)
    visible_start = display._visible_start_ms()
    visible_duration = display._visible_duration_ms()
    plot_w = display._plot_width()
    assert visible_start == pytest.approx(5000.0)
    assert visible_duration == pytest.approx(200.0)

    hxs = sorted(
        {
            _plot_x(ts, visible_start, visible_duration, plot_w)
            for ts, _text, _line, _char, _cp, _is_end, _ruby in tags
            if visible_start <= ts <= visible_start + visible_duration
        }
    )
    gap_lo, gap_hi = max(zip(hxs, hxs[1:]), key=lambda pair: pair[1] - pair[0])
    assert gap_hi - gap_lo > 2 * _HIT_HALF_W + 1
    blank = (gap_lo + gap_hi) // 2

    expected = _expected_handles(
        tags,
        visible_start=visible_start,
        visible_duration=visible_duration,
        plot_width=plot_w,
        left=blank,
        right=blank + 1,
    )
    assert expected == set()

    display.mousePressEvent(_MouseEvent(blank, 60, ctrl=True))
    display.mouseMoveEvent(_MouseEvent(blank + 1, 120, ctrl=True))
    display.mouseReleaseEvent(_release(blank + 1, 120, ctrl=True))

    assert display._selected_handles == set()


@pytest.mark.parametrize(
    ("left", "right"),
    [(30, 120), (880, 970)],
    ids=["leftOfAllHandles", "rightOfAllHandles"],
)
def test_frame_entirely_beside_handles_selects_nothing(qapp, left, right):
    """zoom=50 下框选完全落在所有把手左侧/右侧 → 空选（不得因半宽容差误命中）。"""
    tags = [
        (5050, "a", 0, 0, 0, False, None),
        (5100, "b", 0, 1, 0, False, None),
        (5150, "c", 0, 2, 0, False, None),
    ]
    display = _make_display("waveform", 50.0, 0.5, tags)
    assert display._visible_start_ms() == pytest.approx(5000.0)
    assert display._visible_duration_ms() == pytest.approx(200.0)
    assert display._plot_width() == 1000

    # 独立期望：可见窗 [5000, 5200] 映射到 1000px → 把手 x = 250 / 500 / 750
    assert _plot_x(5050, 5000.0, 200.0, 1000) == 250
    assert _plot_x(5100, 5000.0, 200.0, 1000) == 500
    assert _plot_x(5150, 5000.0, 200.0, 1000) == 750
    if right < 500:
        assert right + _HIT_HALF_W < 250 - _HIT_HALF_W
    else:
        assert left - _HIT_HALF_W > 750 + _HIT_HALF_W

    expected = _expected_handles(
        tags,
        visible_start=5000.0,
        visible_duration=200.0,
        plot_width=1000,
        left=left,
        right=right,
    )
    assert expected == set()

    _drag_marquee(display, left, 20, right, 140)
    assert display._selected_handles == set()


def test_gutter_start_is_plot_origin_for_marquee(qapp):
    """声谱模式从频率轴 gutter 起手：起点被夹到绘图区 x=0，按可见窗左缘算。"""
    tags = _tag_rows(100)
    display = _make_display("spectrum", 4.0, 1.0, tags)
    axis = display._spectrum_axis_width()
    assert axis == _AXIS_W
    assert display._plot_width() == _WIDTH - _AXIS_W
    assert display._visible_start_ms() == pytest.approx(7500.0)
    assert display._visible_duration_ms() == pytest.approx(2500.0)

    right = 400
    expected = _expected_handles(
        tags,
        visible_start=7500.0,
        visible_duration=2500.0,
        plot_width=950,
        left=0,
        right=right,
    )
    assert expected

    display.mousePressEvent(_MouseEvent(10, 40, ctrl=True))  # 10 < axis → 夹到 0
    display.mouseMoveEvent(_MouseEvent(right + axis, 140, ctrl=True))
    rect = display._marquee_rect()
    assert rect is not None and rect.left() == pytest.approx(0.0)
    display.mouseReleaseEvent(_release(right + axis, 140, ctrl=True))

    assert display._selected_handles == expected


def test_release_outside_widget_clamps_to_plot_right_edge(qapp):
    """release 在控件外 (x=2000)：角点夹到绘图区右缘，选中到可见窗末尾。"""
    tags = _tag_rows(100)
    display = _make_display("spectrum", 4.0, 1.0, tags)
    axis = display._spectrum_axis_width()
    assert display._plot_width() == 950
    plot_w = display._plot_width()

    expected = _expected_handles(
        tags,
        visible_start=7500.0,
        visible_duration=2500.0,
        plot_width=plot_w,
        left=300,
        right=plot_w,
    )
    assert expected

    display.mousePressEvent(_MouseEvent(300 + axis, 40, ctrl=True))
    display.mouseMoveEvent(_MouseEvent(2000, 140, ctrl=True))
    rect = display._marquee_rect()
    assert rect is not None and rect.right() == pytest.approx(float(plot_w))
    display.mouseReleaseEvent(_release(2000, 140, ctrl=True))

    assert display._selected_handles == expected


# ── 4. 居中播放头播放中：视窗冻结 / 预览命中稳定 / 松手恢复跟随 ────


def test_center_playhead_freezes_mapping_through_playback(qapp):
    tags = [(4000 + i * 100, "x", 0, i, 0, False, None) for i in range(25)]
    display = WaveformDisplay()
    display.resize(_WIDTH, _MODE_HEIGHT["waveform"])
    display.set_duration(_DURATION_MS)
    display.set_zoom(4.0)
    display.set_center_playhead_mode(True)
    display.set_position(5000)
    display.set_playing(True)
    display.set_time_tags(tags)
    _render(display)

    frozen_start = display._visible_start_ms()
    frozen_duration = display._visible_duration_ms()
    assert frozen_start == pytest.approx(3750.0)  # 5000 - 2500/2
    assert frozen_duration == pytest.approx(2500.0)

    expected_preview = _expected_handles(
        tags,
        visible_start=frozen_start,
        visible_duration=frozen_duration,
        plot_width=1000,
        left=100,
        right=500,
    )
    assert expected_preview

    display.mousePressEvent(_MouseEvent(100, 80, ctrl=True))
    display.mouseMoveEvent(_MouseEvent(500, 80, ctrl=True))
    preview = display._handles_in_marquee(display._marquee_rect())
    assert preview == expected_preview

    # 播放推进：实时居中视窗本应滚动，框选期间必须冻结映射
    for position in (5500, 6000, 7000):
        display.set_position(position)
        assert display._visible_start_ms() == pytest.approx(frozen_start)
        assert display._visible_duration_ms() == pytest.approx(frozen_duration)
        assert display._handles_in_marquee(display._marquee_rect()) == preview

    display.mouseReleaseEvent(_release(500, 80, ctrl=True))
    assert display._selected_handles == expected_preview

    # 松手后恢复跟随：可见窗左缘 = 当前播放头 - 半窗
    assert display._visible_start_ms() == pytest.approx(7000 - frozen_duration / 2)
    assert display._visible_start_ms() != pytest.approx(frozen_start)

    display.set_position(8000)
    assert display._visible_start_ms() == pytest.approx(8000 - frozen_duration / 2)
    display.set_playing(False)


# ── 5. 双谱跨 lane / 高 DPI 逻辑坐标 ─────────────────────────────


def test_dual_marquee_spans_both_lanes_with_visible_mapping(qapp):
    tags = _tag_rows(100)
    display = _make_display("dual", 4.0, 1.0, tags)
    assert display._plot_width() == _WIDTH - _AXIS_W

    centers = sorted({box[3] for box in display._hit_boxes})
    assert len(centers) == 2, "双谱模式两条 lane 各应有一份把手"
    assert centers[0] < display.height() / 2 < centers[1]
    lanes = [{box[1] for box in display._hit_boxes if box[3] == cy} for cy in centers]
    assert lanes[0] == lanes[1] != set()

    left, right = 380, 570
    expected = _expected_handles(
        tags,
        visible_start=7500.0,
        visible_duration=2500.0,
        plot_width=display._plot_width(),
        left=left,
        right=right,
    )
    assert expected and expected <= lanes[0]

    # 纵向跨两条 lane 框选
    _drag_marquee(
        display,
        left + _AXIS_W,
        centers[0] - 10,
        right + _AXIS_W,
        centers[1] + 10,
    )
    assert display._selected_handles == expected

    # 只在上面一条 lane 内框选，也应命中同一组句柄（数据单源）
    display.clear_tag_selection()
    _render(display)
    _drag_marquee(
        display,
        left + _AXIS_W,
        centers[0] - 10,
        right + _AXIS_W,
        centers[0] + 10,
    )
    assert display._selected_handles == expected


def test_high_dpi_keeps_logical_hit_geometry(qapp, monkeypatch):
    """DPR=1.5 只改变静态层物理像素，命中坐标仍按逻辑像素 → 框选结果不变。"""
    tags = _tag_rows(100)
    display = _make_display("spectrum", 4.0, 1.0, tags)
    xs_before = [box[0] for box in display._hit_boxes]
    expected = _expected_handles(
        tags,
        visible_start=7500.0,
        visible_duration=2500.0,
        plot_width=950,
        left=380,
        right=570,
    )
    assert expected

    monkeypatch.setattr(display, "devicePixelRatioF", lambda: 1.5)
    _render(display)
    assert [box[0] for box in display._hit_boxes] == xs_before

    _drag_marquee(
        display,
        380 + _AXIS_W,
        40,
        570 + _AXIS_W,
        140,
    )
    assert display._selected_handles == expected
