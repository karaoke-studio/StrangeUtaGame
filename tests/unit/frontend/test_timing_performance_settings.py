import pytest
from PyQt6.QtCore import QRect, Qt
from PyQt6.QtGui import QRegion

from strange_uta_game.backend.domain import Character, Project, Sentence
from strange_uta_game.frontend.editor.timing import timeline_widget as timeline_module
from strange_uta_game.frontend.editor.timing.timeline_widget import WaveformDisplay
from strange_uta_game.frontend.editor.timing_interface import EditorInterface


class _DummySignal:
    def connect(self, callback):
        pass


class _TimelineThemeProxy:
    changed = _DummySignal()

    def __getattr__(self, name):
        from strange_uta_game.frontend.theme import theme as live_theme
        return getattr(live_theme, name)


def test_ui_refresh_fps_accepts_supported_values():
    assert EditorInterface._normalize_ui_refresh_fps(30) == 30
    assert EditorInterface._normalize_ui_refresh_fps("30") == 30
    assert EditorInterface._normalize_ui_refresh_fps(60) == 60


def test_ui_refresh_fps_falls_back_to_safe_values():
    assert EditorInterface._normalize_ui_refresh_fps(None) == 60
    assert EditorInterface._normalize_ui_refresh_fps("invalid") == 60
    assert EditorInterface._normalize_ui_refresh_fps(15) == 30
    assert EditorInterface._normalize_ui_refresh_fps(45) == 60


def test_waveform_static_layer_is_reused_for_playhead_updates(qapp, monkeypatch):
    monkeypatch.setattr(timeline_module, "theme", _TimelineThemeProxy())
    display = WaveformDisplay()
    display.resize(640, 120)
    display.set_duration(120_000)
    display.show()
    qapp.processEvents()
    calls = 0
    original = display._render_static_layer

    def counted(*args, **kwargs):
        nonlocal calls
        calls += 1
        return original(*args, **kwargs)

    monkeypatch.setattr(display, "_render_static_layer", counted)
    display._invalidate_static_layer()
    display.grab()
    display.set_position(1_000)
    display.grab()

    assert calls == 1


@pytest.mark.parametrize("mode", ["waveform", "spectrum", "dual"])
def test_stationary_view_updates_only_old_and_new_playhead_columns(qapp, monkeypatch, mode):
    display = WaveformDisplay()
    display.set_display_mode(mode)
    display.resize(800, 165)
    display.set_duration(120_000)
    display.set_zoom(1)
    display.set_position(0)
    display.grab()
    updates = []
    monkeypatch.setattr(display, "update", lambda *args: updates.append(args))
    display.set_position(16)
    assert display._current_ms == 16
    assert updates == []
    display.set_position(60_000)
    axis = display._spectrum_axis_width()
    region = QRegion()
    for args in updates:
        region |= QRegion(QRect(*args))
    for x in (axis, axis + display._plot_width() // 2):
        assert region.contains(QRect(x, 0, 1, display.height()).center())
    assert not region.contains(QRect(200, 0, 1, display.height()).center())


def test_centered_edit_between_ticks_reuses_only_current_plot(qapp, qtbot):
    display = WaveformDisplay()
    qtbot.addWidget(display)
    display.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    display.resize(800, 165)
    display.set_duration(60_000)
    display.set_zoom(2)
    display.set_center_playhead_mode(True)
    display.set_playing(True)
    display.set_position(30_000)
    # 隐藏控件的 grab 会额外发送 resizeEvent，必须按真实播放时的可见状态测。
    display.show()
    qapp.processEvents()
    display.grab()
    before = display._plot_layer
    assert before is not None
    assert display.try_add_tag(30_000, "あ", 0, 0, 0, False, None)
    display.set_position(30_000)
    incremental = display.grab().toImage()
    assert display._plot_layer is before
    display._invalidate_static_layer()
    assert display.grab().toImage() == incremental
    after = display._plot_layer
    display.set_position(30_016)
    display.grab()
    assert display._plot_layer is not after
    assert display._visible_start_ms() == 15_016


def test_waveform_static_layer_rebuilds_after_scroll(qapp, monkeypatch):
    monkeypatch.setattr(timeline_module, "theme", _TimelineThemeProxy())
    display = WaveformDisplay()
    display.resize(640, 120)
    display.set_duration(120_000)
    display.grab()
    old_layer = display._static_layer

    display.set_scroll_position(0.25)
    display.grab()

    assert display._static_layer is not old_layer


def test_cached_waveform_matches_forced_full_render(qapp, monkeypatch):
    monkeypatch.setattr(timeline_module, "theme", _TimelineThemeProxy())
    display = WaveformDisplay()
    display.resize(640, 120)
    display.set_duration(120_000)
    display.set_time_tags([
        (1_000, "春", 0, 0, 0, False, "はる"),
        (2_000, "風", 0, 1, 0, False, "かぜ"),
    ])
    display.show()
    qapp.processEvents()
    display.set_position(1_500)
    qapp.processEvents()
    cached = display.grab().toImage()

    display._invalidate_static_layer()
    display.update()
    qapp.processEvents()
    rebuilt = display.grab().toImage()

    assert cached == rebuilt


def test_waveform_static_layer_uses_physical_pixels_on_high_dpi(qapp, monkeypatch):
    monkeypatch.setattr(timeline_module, "theme", _TimelineThemeProxy())
    display = WaveformDisplay()
    monkeypatch.setattr(display, "devicePixelRatioF", lambda: 1.5)

    layer = display._render_static_layer(640, 120, 0.0, 1_000.0, 1_000.0)

    assert layer.devicePixelRatio() == 1.5
    assert layer.width() == 960
    assert layer.height() == 180
    assert layer.deviceIndependentSize().width() == 640
    assert layer.deviceIndependentSize().height() == 120


@pytest.mark.parametrize("dpr", [1.0, 1.25, 1.5, 2.0])
def test_tag_edits_reuse_plot_and_match_full_render(qapp, monkeypatch, dpr):
    display = WaveformDisplay()
    monkeypatch.setattr(display, "devicePixelRatioF", lambda: dpr)
    display.set_duration(10_000)
    display.set_zoom(1.0)
    display.set_tag_edit_enabled(True)
    display.set_tag_char_enabled(True)
    display.set_tag_ruby_enabled(True)
    display.set_playback_range(600, 8300)

    def render():
        return display._render_static_layer(733, 127, 0.0, 10_000.0, 10_000.0).toImage()

    tags = [(100 + i * 55, "春", i // 12, i % 12, 0, False, "はる") for i in range(175)]
    display.set_time_tags(tags)
    render()
    for step in range(6):
        plot = display._plot_layer
        assert plot is not None
        if step == 0:
            assert display.try_add_tag(9750, "声", 14, 7, 0, False, "こえ")
        elif step == 1:
            display.set_time_tags(tags[:62] + [(4100, "風", 5, 2, 0, False, "かぜ")] + tags[63:])
            assert display._warning_time_tags
        elif step == 2:
            display._selected_handles = {display._time_tags[17].handle}
        elif step == 3:
            display._is_dragging_tags = True
            display._drag_delta_ms = 312
        elif step == 4:
            display._reset_drag()
            display.set_tag_ruby_enabled(False)
        else:
            display.set_time_tags([])
        partial = render()
        assert display._plot_layer is plot
        hits = display._hit_boxes.copy()
        display._invalidate_static_layer()
        assert partial == render()
        assert display._hit_boxes == hits

    display.set_playback_range(950, 7400)
    assert display._plot_layer is None


class _Label:
    def __init__(self):
        self.text = ""

    def setText(self, text):
        self.text = text


def _status_editor(project):
    editor = type("StatusEditor", (), {})()
    editor._project = project
    editor._status_line_cache = {}
    editor._status_cache_project_id = None
    editor._status_meaningful_total = 0
    editor._status_timed_total = 0
    editor._status_needs_guide_total = 0
    editor.lbl_progress = _Label()
    editor.lbl_needs_guide = _Label()
    editor.tr = lambda text: text
    editor._status_for_sentence = EditorInterface._status_for_sentence
    editor._rebuild_status_cache = lambda: EditorInterface._rebuild_status_cache(editor)
    editor._status_cache_is_valid = lambda: EditorInterface._status_cache_is_valid(editor)
    editor._render_cached_status = lambda: EditorInterface._render_cached_status(editor)
    return editor


def test_status_update_recomputes_only_changed_line(monkeypatch):
    first = Sentence(singer_id="s", characters=[Character(char="a", check_count=1)])
    second = Sentence(singer_id="s", characters=[Character(char="b", check_count=1)])
    project = Project(sentences=[first, second])
    editor = _status_editor(project)
    EditorInterface._rebuild_status_cache(editor)
    calls = []
    original = EditorInterface._status_for_sentence

    def counted(sentence):
        calls.append(sentence)
        return original(sentence)

    editor._status_for_sentence = counted
    first.characters[0].add_timestamp(100, 0)
    EditorInterface._update_status_line(editor, 0)

    assert calls == [first]
    assert editor._status_timed_total == 1
    assert "1/2" in editor.lbl_progress.text
