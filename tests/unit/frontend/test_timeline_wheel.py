from __future__ import annotations

import pytest
from PyQt6.QtCore import Qt

from strange_uta_game.frontend.editor import trackpad
from strange_uta_game.frontend.editor.timing.timeline_widget import WaveformDisplay

from ._wheel import pinch_event, wheel_event


def _display(qapp) -> WaveformDisplay:
    display = WaveformDisplay()
    display.resize(1_000, 100)
    display.set_duration(10_000)
    display.set_zoom(10.0)
    display.set_scroll_position(0.5)
    return display


def test_plain_wheel_pans_without_changing_zoom(qapp):
    display = _display(qapp)
    event = wheel_event(angle=(0, -120), pixels=(0, -2))

    display.wheelEvent(event)

    assert display._zoom_factor == 10.0
    assert display._scroll_position == 0.51
    assert display._auto_scroll_suspended
    assert event.isAccepted()


def test_ctrl_wheel_zooms_around_pointer(qapp):
    display = _display(qapp)
    event = wheel_event(angle=(0, 120), modifiers=Qt.KeyboardModifier.ControlModifier)

    display.wheelEvent(event)

    assert display._zoom_factor == 12.0
    # 指针下的音频位置在缩放前后保持不变。
    assert display._scroll_position == 0.5 + 0.25 / 10.0 - 0.25 / 12.0
    assert display._auto_scroll_suspended
    assert event.isAccepted()


def test_plain_wheel_clamps_at_timeline_edges(qapp):
    display = _display(qapp)
    display.set_scroll_position(0.0)

    display.wheelEvent(wheel_event(angle=(0, 120)))

    assert display._scroll_position == 0.0


@pytest.fixture
def mac_display(qapp, monkeypatch):
    monkeypatch.setattr(trackpad, "IS_MACOS", True)
    return _display(qapp)


@pytest.mark.parametrize("centered", [False, True])
def test_swipe_preserves_pixels_and_holds_view_during_playback(mac_display, centered):
    display = mac_display
    display.set_center_playhead_mode(centered)
    display.set_position(5500)
    display.set_playing(True)
    moves = []
    display.scroll_position_changed.connect(moves.append)

    # 此时 1000px 对应 1000ms。Qt 已处理自然滚动方向，惯性阶段仍沿横轴。
    display.wheelEvent(wheel_event(phase=Qt.ScrollPhase.ScrollBegin))
    display.wheelEvent(
        wheel_event(
            pixels=(-24, 1),
            angle=(-48, 2),
            inverted=True,
            phase=Qt.ScrollPhase.ScrollUpdate,
        )
    )
    display.wheelEvent(wheel_event(pixels=(-2, 9), phase=Qt.ScrollPhase.ScrollMomentum))
    display.wheelEvent(wheel_event(phase=Qt.ScrollPhase.ScrollEnd))
    display.set_position(9000)

    assert moves == pytest.approx([0.5024, 0.5026])
    assert display._x_to_time(0) == 5026
    assert display._x_to_time(1000) == 6026
    display.set_playing(False)
    display.set_playing(True)
    display.set_position(9000)
    assert display._x_to_time(500) == 9000


def test_pinch_keeps_cursor_time_in_spectrum_and_syncs_zoom(qapp, mac_display):
    display = mac_display
    display.set_display_mode("spectrum")
    display.set_playing(True)
    zooms = []
    display.zoom_changed.connect(zooms.append)
    anchor = display._x_to_time(250)
    qapp.sendEvent(
        display, pinch_event(display, 0, kind=Qt.NativeGestureType.BeginNativeGesture)
    )
    qapp.sendEvent(display, pinch_event(display, 0.25))
    display.set_position(9000)

    assert zooms == [12.5]
    assert display._x_to_time(250) == anchor
    qapp.sendEvent(display, pinch_event(display, -0.2))
    qapp.sendEvent(
        display, pinch_event(display, 0, kind=Qt.NativeGestureType.EndNativeGesture)
    )
    assert zooms == [12.5, 10.0]
    assert display._x_to_time(0) == 5000


@pytest.mark.parametrize(
    "key", [Qt.KeyboardModifier.ControlModifier, Qt.KeyboardModifier.MetaModifier]
)
def test_ctrl_swipe_zooms_by_total_distance(mac_display, key):
    for _ in range(10):
        mac_display.wheelEvent(
            wheel_event(
                pixels=(0, 4),
                angle=(0, 8),
                modifiers=key,
                phase=Qt.ScrollPhase.ScrollUpdate,
            )
        )
    assert mac_display._zoom_factor == pytest.approx(12.0)
    assert mac_display._x_to_time(250) == 5250


def test_disabled_timeline_rejects_pan_and_pinch(mac_display, qapp):
    mac_display.set_zoom_enabled(False)
    mac_display.wheelEvent(wheel_event(pixels=(-24, 0)))
    qapp.sendEvent(mac_display, pinch_event(mac_display, 0.25))
    assert mac_display._x_to_time(0) == 5000
    assert mac_display._x_to_time(1000) == 6000


def test_non_mac_wheel_keeps_angle_steps_and_ignores_pinch(qapp, monkeypatch):
    monkeypatch.setattr(trackpad, "IS_MACOS", False)
    display = _display(qapp)
    display.wheelEvent(
        wheel_event(
            pixels=(0, 4),
            angle=(0, 8),
            modifiers=Qt.KeyboardModifier.ControlModifier,
            phase=Qt.ScrollPhase.ScrollUpdate,
        )
    )
    qapp.sendEvent(display, pinch_event(display, 0.25))
    assert display._zoom_factor == 12.0
