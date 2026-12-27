from __future__ import annotations


import pytest
from PyQt6.QtCore import QRect, Qt
from PyQt6.QtGui import QImage, QRegion
from PyQt6.QtWidgets import QApplication

from strange_uta_game.backend.domain import Character, LyricTrack, Project, Ruby, RubyPart, Sentence, Singer
from strange_uta_game.frontend.editor import trackpad
from strange_uta_game.frontend.editor.timing import karaoke_preview as preview_module

from ._wheel import wheel_event


@pytest.fixture(scope="session")
def qapp():
    # QApplication 销毁会同时删除全局 theme，后续界面测试仍要使用它。
    app = QApplication.instance() or QApplication([])
    yield app


def test_full_width_space_is_skipped_by_wipe():
    assert preview_module._wipe_ink_bounds(None, "\u3000") == (0, 0)


def test_space_without_rhythm_consumes_no_wipe_time(qapp, monkeypatch):
    """回归：无节奏点空格是无渲染字符，不得占用走字时长。

    「あ い。」（あ=1000、い=2000、停顿点 3000，空格 cc=0 无时间戳）：
    旧算法把空格的排版宽度计入加权，空格分走一段时间而绘制层又因无墨水
    跳过它——走字在空格处停顿、后续字符窗口被压缩（前一字加「。」停顿
    标记时空格落入停顿区间才不受影响）。修复后空格得到零时长窗口，
    あ 的 wipe 一直延伸到 い 的起始时间。
    """
    monkeypatch.setattr(preview_module, "theme", _DummyTheme())
    singer_id = "s"
    end_char = Character(
        char="。", check_count=0, is_sentence_end=True, singer_id=singer_id
    )
    end_char.set_sentence_end_ts(3000)
    sentence = Sentence(
        singer_id=singer_id,
        characters=[
            Character(char="あ", check_count=1, timestamps=[1000], singer_id=singer_id),
            Character(char=" ", check_count=0, singer_id=singer_id),
            Character(char="い", check_count=1, timestamps=[2000], singer_id=singer_id),
            end_char,
        ],
    )
    preview = preview_module.KaraokePreview()
    preview.set_project(_project_from([sentence]))

    wt = preview._sentence_cache[(0, "cur")]["char_wipe_times"]

    # 空格：零时长窗口，瞬时跨过，不占走字时间
    assert wt[1][0] == wt[1][1] == 2000
    # あ：wipe 延伸到 い 的起始（旧算法会提前结束再停顿）
    assert wt[0] == (1000, 2000)
    # 末段不受影响：い 从 2000 起步、。收尾于停顿点 3000
    assert wt[2][0] == 2000
    assert wt[3][1] == 3000


def _char(text: str, ruby: str, *, linked: bool = False) -> Character:
    ch = Character(
        char=text,
        check_count=1,
        timestamps=[1000],
        linked_to_next=linked,
    )
    ch.set_ruby(Ruby(parts=[RubyPart(text=ruby)]))
    ch.push_to_ruby()
    return ch


def _ruby_char(
    text: str,
    parts: list[str],
    *,
    check_count: int,
    timestamps: list[int],
    linked: bool = False,
) -> Character:
    ch = Character(
        char=text,
        check_count=check_count,
        timestamps=timestamps,
        linked_to_next=linked,
    )
    ch.set_ruby(Ruby(parts=[RubyPart(text=part) for part in parts]))
    return ch


@pytest.mark.parametrize(
    "timestamps,expected",
    [
        ([], [("は", False), ("な", False)]),
        ([1000], [("は", True), ("な", False)]),
        ([1000, 1200], [("は", True), ("な", True)]),
    ],
)
def test_ruby_timing_chunks_follow_checkpoint_timestamps(timestamps, expected):
    flower = _ruby_char(
        "花", ["は", "な"], check_count=2, timestamps=timestamps
    )

    assert preview_module._ruby_timing_chunks([flower], [0]) == expected


def test_ruby_timing_chunks_keep_zero_checkpoint_ruby_untimed():
    no_checkpoint = _ruby_char(
        "々", ["お", "な", "じ"], check_count=0, timestamps=[]
    )

    assert preview_module._ruby_timing_chunks([no_checkpoint], [0]) == [
        ("お", False),
        ("な", False),
        ("じ", False),
    ]


def test_linked_ruby_timing_chunks_keep_each_char_part_ownership():
    characters = [
        _ruby_char(
            "頂", ["ちょ", "う"], check_count=2, timestamps=[1000], linked=True
        ),
        _ruby_char("戴", ["だ", "い"], check_count=2, timestamps=[1200, 1400]),
    ]

    assert preview_module._ruby_timing_chunks(characters, [0, 1]) == [
        ("ちょ", True),
        ("う", False),
        ("だ", True),
        ("い", True),
    ]


def test_ruby_timed_spans_keep_multi_codepoint_mora_atomic(qapp):
    preview = preview_module.KaraokePreview()
    fm = preview._fm_ruby

    text, spans = preview_module._ruby_timed_spans(
        fm, [("ちょ", True), ("う", False)]
    )

    assert text == "ちょう"
    assert spans == [(0, fm.horizontalAdvance("ちょ"))]


def test_refresh_ruby_timing_state_preserves_wipe_cache(qapp, monkeypatch):
    """退格清轴只更新 Ruby 底色，已缓存的走字时间轴不变。"""
    monkeypatch.setattr(preview_module, "theme", _DummyTheme())
    flower = _ruby_char(
        "花", ["は", "な"], check_count=2, timestamps=[1000, 1200]
    )
    sentence = Sentence(singer_id="s", characters=[flower])
    preview = preview_module.KaraokePreview()
    preview.set_duration(2000)
    preview.set_project(_project_from([sentence]))

    entry = preview._sentence_cache[(0, "cur")]
    wipe_times = entry["char_wipe_times"]
    part_anchors = entry["char_part_anchors"]
    group_wipe = entry["group_ruby_wipe"]
    assert entry["char_ruby_timed_spans"][0]

    flower.clear_timestamps()
    preview._refresh_ruby_timing_state(0)

    refreshed_entry = preview._sentence_cache[(0, "cur")]
    assert refreshed_entry is entry
    assert refreshed_entry["char_wipe_times"] is wipe_times
    assert refreshed_entry["char_part_anchors"] is part_anchors
    assert refreshed_entry["group_ruby_wipe"] is group_wipe
    assert refreshed_entry["char_ruby_timed_spans"][0] == []


@pytest.mark.parametrize(
    "color,foreground,background,expected",
    [
        ("#FFFFFF", "#FFFFFF", "#1E1E1E", 1.0),
        ("#888888", "#FFFFFF", "#1E1E1E", (0x88 - 0x1E) / (0xFF - 0x1E)),
        ("#000000", "#000000", "#FFFFFF", 1.0),
        ("#666666", "#000000", "#FFFFFF", (0xFF - 0x66) / 0xFF),
    ],
)
def test_ruby_focus_alpha_follows_existing_line_gray(
    color, foreground, background, expected
):
    actual = preview_module._foreground_alpha_for_color(
        preview_module.QColor(color),
        preview_module.QColor(foreground),
        preview_module.QColor(background),
    )

    assert actual == pytest.approx(expected, abs=0.005)


def test_ruby_timing_base_scales_both_states_with_focus_limit(qapp):
    """已打轴和未打轴的注音应分别符合当前行的 100% 和 30% 不透明度。"""
    from PyQt6.QtGui import QColor, QFontMetrics, QPainter

    font = qapp.font()
    font.setPixelSize(28)
    fm = QFontMetrics(font)
    text = "はな"
    split = fm.horizontalAdvance("は")
    foreground = QColor("#FFFFFF")

    def render(alpha=None):
        image = QImage(120, 72, QImage.Format.Format_ARGB32_Premultiplied)
        image.fill(0)
        painter = QPainter(image)
        painter.setFont(font)
        if alpha is None:
            preview_module._draw_ruby_timing_base(
                painter, 8, 48, text, [(0, split)], fm, foreground, 0.40,
            )
        else:
            color = QColor(foreground)
            color.setAlphaF(alpha)
            painter.setPen(color)
            painter.drawText(8, 48, text)
        painter.end()
        return image

    actual = render()
    left = QRect(0, 0, 8 + split, actual.height())
    right = QRect(8 + split, 0, actual.width() - 8 - split, actual.height())
    assert actual.copy(left) == render(0.40).copy(left)
    assert actual.copy(right) == render(0.12).copy(right)


def test_ruby_base_restores_plain_color_when_preview_guide_is_disabled(qapp):
    class RecordingPainter:
        def __init__(self):
            self.pens = []
            self.draw_count = 0

        def setPen(self, color):
            self.pens.append(preview_module.QColor(color))

        def drawText(self, *args):
            self.draw_count += 1

        def save(self):
            pytest.fail("关闭打轴指引时不应进入注音状态分层绘制")

    preview = preview_module.KaraokePreview()
    fm = preview._fm_ruby
    fallback_color = preview_module.QColor("#777777")
    painter = RecordingPainter()

    preview_module._draw_ruby_base(
        painter,
        0,
        fm.ascent() + 2,
        "はな",
        [(0, fm.horizontalAdvance("は"))],
        fm,
        preview_module.QColor("#FFFFFF"),
        1.0,
        guide_enabled=False,
        fallback_color=fallback_color,
    )

    assert [color.name() for color in painter.pens] == [fallback_color.name()]
    assert painter.pens[0].alpha() == fallback_color.alpha()
    assert painter.draw_count == 1


def _project_with_linked_word() -> Project:
    singer = Singer(name="default", is_default=True)
    return Project(
        singers=[singer],
        sentences=[
            Sentence(
                singer_id=singer.id,
                characters=[
                    _char("長", "なが", linked=True),
                    _char("連", "れん", linked=True),
                    _char("詞", "し"),
                ],
            )
        ],
    )


class _DummySignal:
    def connect(self, callback):
        pass


class _DummyTheme:
    changed = _DummySignal()


def test_position_and_focus_changes_do_not_invalidate_render_cache(qapp, monkeypatch):
    monkeypatch.setattr(preview_module, "theme", _DummyTheme())

    preview = preview_module.KaraokePreview()
    preview.set_project(_project_with_linked_word())

    assert preview._sentence_cache
    cached_entries = {
        font_key: preview._sentence_cache[(0, font_key)]
        for font_key in ("cur", "ctx")
    }
    global_version = preview._global_version

    preview.set_current_position(0, 1)
    preview.set_focus_position(0, 2)
    preview.scroll_current_line_to_center()
    preview.request_repaint()

    assert preview._global_version == global_version
    for font_key, cached_entry in cached_entries.items():
        assert preview._sentence_cache[(0, font_key)] is cached_entry

    preview._update_display()

    assert preview._global_version == global_version + 1


def test_playback_tick_repaints_only_dynamic_row(qapp, monkeypatch):
    monkeypatch.setattr(preview_module, "theme", _DummyTheme())
    preview = preview_module.KaraokePreview()
    preview.resize(800, 560)
    preview.set_project(_plain_project(line_count=20, chars_per_line=4))
    preview._is_playing = True
    preview._auto_scroll_enabled = False
    preview._current_line_idx = 6
    preview._scroll_center_line = 6.0
    dirty = []
    monkeypatch.setattr(preview, "update", lambda *args: dirty.append(args))

    preview.set_current_time_ms(1234)

    assert len(dirty) == 1
    assert len(dirty[0]) == 1
    rect = dirty[0][0]
    assert isinstance(rect, preview_module.QRect)
    assert 0 < rect.height() < preview.height()


@pytest.mark.parametrize(
    "scroll_mode,expected_visual",
    [("auto", 6), ("always", 6), ("never", 2)],
)
def test_visual_current_follows_playback_when_auto_scrolling(
    qapp, monkeypatch, scroll_mode, expected_visual
):
    """1.5.0 语义：自动滚动激活时播放行就是视觉当前行（大字号/行号高亮）。

    从不滚动模式没有播放行跟随，视觉当前行回落到编辑光标行。
    """
    monkeypatch.setattr(preview_module, "theme", _DummyTheme())
    preview = preview_module.KaraokePreview()
    preview.set_project(_plain_project(line_count=8, chars_per_line=1))
    preview._current_line_idx = 2
    preview._last_auto_scroll_line_idx = 6
    preview._is_playing = True
    preview.set_scroll_mode(scroll_mode)

    assert preview._effective_current_line() == expected_visual
    assert preview._current_line_idx == 2


@pytest.mark.parametrize("scroll_mode", ["auto", "always"])
def test_playback_line_change_never_changes_current_line(
    qapp, monkeypatch, scroll_mode
):
    monkeypatch.setattr(preview_module, "theme", _DummyTheme())
    preview = preview_module.KaraokePreview()
    preview.set_project(_plain_project(line_count=8, chars_per_line=1))
    preview._line_switch_points = [(100, 0), (200, 6)]
    preview._current_line_idx = 2
    preview._scroll_center_line = 2.0
    preview._last_auto_scroll_line_idx = 0
    preview._is_playing = True
    preview.set_scroll_mode(scroll_mode)

    preview.set_current_time_ms(250)

    assert preview._current_line_idx == 2
    assert preview._last_auto_scroll_line_idx == 6
    assert preview._scroll_center_line == 6.0


def test_playback_line_change_never_scrolls_in_never_mode(qapp, monkeypatch):
    monkeypatch.setattr(preview_module, "theme", _DummyTheme())
    preview = preview_module.KaraokePreview()
    preview.set_project(_plain_project(line_count=8, chars_per_line=1))
    preview._line_switch_points = [(100, 0), (200, 6)]
    preview._current_line_idx = 2
    preview._scroll_center_line = 2.0
    preview._last_auto_scroll_line_idx = 0
    preview._is_playing = True
    preview.set_scroll_mode("never")

    preview.set_current_time_ms(250)

    assert preview._current_line_idx == 2
    assert preview._last_auto_scroll_line_idx == 0
    assert preview._scroll_center_line == 2.0


@pytest.mark.parametrize("scroll_mode", ["auto", "always"])
def test_follow_scroll_repaint_covers_playback_row(qapp, monkeypatch, scroll_mode):
    """自动滚动播放中：播放行（视觉当前行）行带必须被逐帧重绘覆盖。"""
    monkeypatch.setattr(preview_module, "theme", _DummyTheme())
    preview = preview_module.KaraokePreview()
    preview.resize(800, 560)
    preview.set_project(_plain_project(line_count=8, chars_per_line=1))
    preview._current_line_idx = 2
    preview._last_auto_scroll_line_idx = 6
    preview._is_playing = True
    preview.set_scroll_mode(scroll_mode)
    # 自动滚动激活时视口跟随播放行，居中到行 6
    preview._scroll_center_line = 6.0
    dirty = []
    monkeypatch.setattr(preview, "update", lambda *args: dirty.append(args))

    preview._update_dynamic_playback_rows()

    assert dirty and len(dirty[-1]) == 1
    expected = preview._line_repaint_rect(6)
    assert dirty[-1][0].contains(expected)


def test_never_scroll_playback_wipe_rows_still_repainted(qapp, monkeypatch):
    """回归（1.5.1）：从不滚动模式下播放行走字曾整体冻结。

    播放行不进 ``_last_auto_scroll_line_idx``（never 模式不更新它），
    局部重绘必须通过 wipe 时间区间把播放行带出来；编辑光标行照常刷新。
    """
    monkeypatch.setattr(preview_module, "theme", _DummyTheme())
    singer_id = "s"
    preview = preview_module.KaraokePreview()
    preview.resize(800, 560)
    preview.set_project(
        _project_from([_stamped_line(singer_id, (i + 1) * 1000) for i in range(8)])
    )
    preview.set_current_position(2, 0)
    preview.set_scroll_mode("never")
    preview._is_playing = True
    preview.set_current_time_ms(6500)  # 首帧：时间从 0 跳入 → 全量

    dirty = []
    monkeypatch.setattr(preview, "update", lambda *args: dirty.append(args))

    preview.set_current_time_ms(6600)  # 行 5 演唱中，正常帧间推进

    assert dirty and len(dirty[-1]) == 1
    rect = dirty[-1][0]
    assert rect.contains(preview._line_repaint_rect(5))   # 播放行走字
    assert rect.contains(preview._line_repaint_rect(2))   # 编辑光标行
    assert 0 < rect.height() < preview.height()           # 仍是局部重绘


def test_seek_jump_requests_full_repaint(qapp, monkeypatch):
    """大跨度 seek 跨过多行 wipe 区间 → 受影响行过多，回退全量重绘。"""
    monkeypatch.setattr(preview_module, "theme", _DummyTheme())
    singer_id = "s"
    preview = preview_module.KaraokePreview()
    preview.resize(800, 560)
    preview.set_project(
        _project_from([_stamped_line(singer_id, (i + 1) * 1000) for i in range(8)])
    )
    preview.set_scroll_mode("never")
    preview._is_playing = True
    preview.set_current_time_ms(1500)
    dirty = []
    monkeypatch.setattr(preview, "update", lambda *args: dirty.append(args))

    preview.set_current_time_ms(7500)

    assert dirty and dirty[-1] == ()


def test_playback_line_change_requests_full_repaint(qapp, monkeypatch):
    monkeypatch.setattr(preview_module, "theme", _DummyTheme())
    preview = preview_module.KaraokePreview()
    preview.resize(800, 560)
    project = _plain_project(line_count=3, chars_per_line=1)
    project.sentences[0].characters[0].timestamps = [100]
    project.sentences[1].characters[0].timestamps = [200]
    preview.set_project(project)
    preview.set_playing(True)
    preview._line_switch_points = [(100, 0), (200, 1)]
    preview._last_auto_scroll_line_idx = 0
    dirty = []
    monkeypatch.setattr(preview, "update", lambda *args: dirty.append(args))

    preview.set_current_time_ms(250)

    assert dirty and dirty[-1] == ()


def test_partial_lyric_repaint_matches_full_render(qapp, monkeypatch):
    preview = preview_module.KaraokePreview()
    preview.resize(800, 560)
    preview.set_project(_project_with_linked_word())
    preview.show()
    preview.set_playing(True)
    preview._auto_scroll_enabled = False
    qapp.processEvents()

    preview.set_current_time_ms(1_050)
    qapp.processEvents()
    partial = preview.grab().toImage()

    preview.update()
    qapp.processEvents()
    full = preview.grab().toImage()

    assert partial == full


def test_line_repaint_rect_covers_ruby_ink_and_checkpoint_markers(
    qapp, monkeypatch
):
    """回归（1.5.1）：重绘行带按几何行带（height/可见行数）裁剪时，
    22 号字当前行的 Ruby 顶端会落在重绘区外，走字出现"只有下半在动"。

    行带必须覆盖行内容真实外沿：Ruby wipe 裁剪区顶端（基线上方
    ascent + ruby_spacing + ruby 字高 + 2px）与节奏点 marker 底端
    （基线下方 descent + cp_spacing + marker 字高 + 2px）。
    """
    monkeypatch.setattr(preview_module, "theme", _DummyTheme())
    preview = preview_module.KaraokePreview()
    preview.resize(800, 560)
    preview.set_project(_plain_project(line_count=8, chars_per_line=4))
    preview._scroll_center_line = 4.0

    for line_idx, is_current_row in ((4, True), (2, False)):
        rect = preview._line_repaint_rect(line_idx)
        line_height = preview.height() / preview._visible_lines
        y_center = (
            preview.height() / 2.0
            + (line_idx - preview._scroll_center_line) * line_height
        )
        fm_main = preview._fm_current if is_current_row else preview._fm_context
        ruby_clip_top = (
            y_center
            - fm_main.ascent()
            - preview._ruby_spacing
            - preview._fm_ruby.ascent()
            - 2
        )
        marker_bottom = (
            y_center
            + fm_main.descent()
            + preview._cp_spacing
            + preview._fm_checkpoint.height()
            + 2
        )
        assert rect.top() <= ruby_clip_top, line_idx
        assert rect.bottom() >= marker_bottom - 1, line_idx
        assert rect.height() < preview.height()


def test_line_invalidation_advances_uncached_line_version(qapp, monkeypatch):
    monkeypatch.setattr(preview_module, "theme", _DummyTheme())

    preview = preview_module.KaraokePreview()
    preview.set_project(_project_with_linked_word())

    assert preview._sentence_cache
    assert preview._line_versions.get(0, 0) == 0

    preview._invalidate_line(0)

    assert preview._line_versions[0] == 1


# ---------- _invalidate_line_and_dependents 闭包语义 ----------

def _skip_line(singer_id: str) -> Sentence:
    """全 cc=0 且无时间戳——next/prev 扫描都会跳过它。"""
    return Sentence(
        singer_id=singer_id,
        characters=[Character(char="·", check_count=0, singer_id=singer_id)],
    )


def _stamped_line(singer_id: str, ts: int) -> Sentence:
    """有时间戳——两种扫描都会停在此行并产出 ts。"""
    return Sentence(
        singer_id=singer_id,
        characters=[
            Character(char="あ", check_count=1, timestamps=[ts], singer_id=singer_id)
        ],
    )


def _barrier_line(singer_id: str) -> Sentence:
    """cc>0 但 timestamps 为空——两种扫描的「未完整打轴」屏障。"""
    return Sentence(
        singer_id=singer_id,
        characters=[Character(char="あ", check_count=1, singer_id=singer_id)],
    )


def _project_from(sentences: list[Sentence]) -> Project:
    singer = Singer(name="default", is_default=True)
    for s in sentences:
        s.singer_id = singer.id
        for ch in s.characters:
            ch.singer_id = singer.id
    return Project(singers=[singer], sentences=sentences)


def _versions_after_invalidate(preview, changed_idx: int) -> dict[int, int]:
    """快照 invalidate 前后的 line_versions 增量。"""
    before = {i: preview._line_versions.get(i, 0) for i in range(len(preview._project.sentences))}
    preview._invalidate_line_and_dependents(changed_idx)
    return {
        i: preview._line_versions.get(i, 0) - before[i]
        for i in range(len(preview._project.sentences))
    }


def test_invalidate_dependents_spans_skipped_lines_both_sides(qapp, monkeypatch):
    """A · B(skip) · C · D(skip) · E：改 C 时 A、E 都应被失效。"""
    monkeypatch.setattr(preview_module, "theme", _DummyTheme())
    singer_id = "s"
    sentences = [
        _stamped_line(singer_id, 1000),  # 0 = A
        _skip_line(singer_id),            # 1 = B (skip)
        _stamped_line(singer_id, 3000),  # 2 = C (changed)
        _skip_line(singer_id),            # 3 = D (skip)
        _stamped_line(singer_id, 5000),  # 4 = E
    ]
    preview = preview_module.KaraokePreview()
    preview.set_project(_project_from(sentences))

    delta = _versions_after_invalidate(preview, 2)

    # C 自身 + 跨 B 到 A、跨 D 到 E 全部应失效一次
    assert delta == {0: 1, 1: 1, 2: 1, 3: 1, 4: 1}


def test_invalidate_dependents_stops_at_yielding_neighbor(qapp, monkeypatch):
    """A · B(stamped) · C · D(stamped) · E：改 C 时 A、E 不应被失效。"""
    monkeypatch.setattr(preview_module, "theme", _DummyTheme())
    singer_id = "s"
    sentences = [
        _stamped_line(singer_id, 1000),  # 0 = A (远端，不应受影响)
        _stamped_line(singer_id, 2000),  # 1 = B (yields ts → next-scan 屏障)
        _stamped_line(singer_id, 3000),  # 2 = C
        _stamped_line(singer_id, 4000),  # 3 = D (yields ts → prev-scan 屏障)
        _stamped_line(singer_id, 5000),  # 4 = E (远端，不应受影响)
    ]
    preview = preview_module.KaraokePreview()
    preview.set_project(_project_from(sentences))

    delta = _versions_after_invalidate(preview, 2)

    # C 及 B、D 失效；A、E 不应被波及
    assert delta == {0: 0, 1: 1, 2: 1, 3: 1, 4: 0}


def test_invalidate_dependents_stops_at_barrier(qapp, monkeypatch):
    """A · B(barrier) · C · D(barrier) · E：屏障行本身被失效，再向外不扩散。"""
    monkeypatch.setattr(preview_module, "theme", _DummyTheme())
    singer_id = "s"
    sentences = [
        _stamped_line(singer_id, 1000),  # 0 = A (远端)
        _barrier_line(singer_id),         # 1 = B (barrier)
        _stamped_line(singer_id, 3000),  # 2 = C
        _barrier_line(singer_id),         # 3 = D (barrier)
        _stamped_line(singer_id, 5000),  # 4 = E (远端)
    ]
    preview = preview_module.KaraokePreview()
    preview.set_project(_project_from(sentences))

    delta = _versions_after_invalidate(preview, 2)

    assert delta == {0: 0, 1: 1, 2: 1, 3: 1, 4: 0}


def test_invalidate_dependents_extends_to_list_boundary(qapp, monkeypatch):
    """C · D(skip) · E(skip)：改 C 时 D、E 直到列表末尾都应被失效。"""
    monkeypatch.setattr(preview_module, "theme", _DummyTheme())
    singer_id = "s"
    sentences = [
        _stamped_line(singer_id, 1000),  # 0 = C (changed)
        _skip_line(singer_id),            # 1 = D
        _skip_line(singer_id),            # 2 = E
    ]
    preview = preview_module.KaraokePreview()
    preview.set_project(_project_from(sentences))

    delta = _versions_after_invalidate(preview, 0)

    assert delta == {0: 1, 1: 1, 2: 1}


def _plain_project(line_count: int, chars_per_line: int) -> Project:
    singer = Singer(name="default", is_default=True)
    sentences = [
        Sentence(
            singer_id=singer.id,
            characters=[
                Character(char="长", check_count=0, singer_id=singer.id)
                for _ in range(chars_per_line)
            ],
        )
        for _ in range(line_count)
    ]
    return Project(singers=[singer], sentences=sentences)


def test_horizontal_scrollbar_only_appears_for_overflow(qapp, monkeypatch):
    monkeypatch.setattr(preview_module, "theme", _DummyTheme())
    preview = preview_module.KaraokePreview()
    preview.resize(320, 400)
    preview.show()
    preview.set_project(_plain_project(line_count=1, chars_per_line=40))

    assert preview._horizontal_scrollbar.isVisible()
    assert preview._horizontal_scrollbar.maximum() > 0

    preview.resize(4000, 400)

    assert not preview._horizontal_scrollbar.isVisible()
    assert preview._horizontal_scrollbar.value() == 0


def test_alt_wheel_scrolls_horizontally_without_using_vertical_scroll(qtbot):
    preview = preview_module.KaraokePreview()
    qtbot.addWidget(preview)
    preview.resize(320, 400)
    preview.show()
    preview.set_project(_plain_project(line_count=8, chars_per_line=40))

    horizontal_before = preview._horizontal_scrollbar.value()
    vertical_before = preview._scroll_center_line
    alt_wheel = wheel_event(angle=(0, -120), modifiers=Qt.KeyboardModifier.AltModifier)
    preview.wheelEvent(alt_wheel)

    assert alt_wheel.isAccepted()
    assert preview._horizontal_scrollbar.value() > horizontal_before
    assert preview._scroll_center_line == vertical_before

    horizontal_after_alt = preview._horizontal_scrollbar.value()
    preview.wheelEvent(wheel_event(angle=(0, -120)))

    qtbot.waitUntil(lambda: preview._scroll_center_line == vertical_before + 1)
    assert preview._horizontal_scrollbar.value() == horizontal_after_alt


def test_trackpad_browses_long_lines_and_rows_independently(qapp, monkeypatch):
    monkeypatch.setattr(trackpad, "IS_MACOS", True)
    monkeypatch.setattr(preview_module, "theme", _DummyTheme())
    preview = preview_module.KaraokePreview()
    preview.resize(320, 400)
    preview.show()
    preview.set_project(_plain_project(line_count=8, chars_per_line=40))
    bar = preview._horizontal_scrollbar
    start = bar.value()
    interactions = []
    preview.user_interaction_during_auto_scroll.connect(
        lambda: interactions.append(True)
    )

    preview.wheelEvent(wheel_event(pixels=(-23, -1), phase=Qt.ScrollPhase.ScrollBegin))
    preview.wheelEvent(
        wheel_event(pixels=(-2, -6), phase=Qt.ScrollPhase.ScrollMomentum)
    )
    preview.wheelEvent(wheel_event(phase=Qt.ScrollPhase.ScrollEnd))

    assert bar.value() == start + 25
    assert preview._scroll_center_line == 0
    assert interactions

    interactions.clear()
    preview.wheelEvent(wheel_event(pixels=(-1, -15), phase=Qt.ScrollPhase.ScrollBegin))
    assert preview._scroll_center_line == pytest.approx(
        15 * preview._visible_lines / 400
    )
    assert bar.value() == start + 25
    assert interactions
    preview.close()

def test_load_prewarms_saved_cursor_instead_of_the_previous_viewport(qapp):
    preview = preview_module.KaraokePreview()
    preview.resize(800, 560)
    project = _plain_project(line_count=100, chars_per_line=4)
    preview.set_project(project)
    project.active_track.cursor = (80, 1, 0)
    project.tracks.append(LyricTrack(sentences=[_barrier_line("s") for _ in range(100)]))
    preview.set_project(project)
    assert preview._scroll_center_line == 80
    assert (80, "cur") in preview._sentence_cache
    assert (80, "ctx") in preview._sentence_cache
    assert (80, "ref:" + project.tracks[1].id) in preview._sentence_cache
    assert all(idx > 60 for idx, _ in preview._sentence_cache)


def test_prewarm_targets_current_line_and_visible_window(qapp, monkeypatch):
    """双路预热：打开只预热 current_line 附近一屏；滚动停稳预热新可视窗口；
    每行保留 cur/ctx 两种状态，版本未失效时直接复用。"""
    monkeypatch.setattr(preview_module, "theme", _DummyTheme())
    preview = preview_module.KaraokePreview()
    preview.resize(800, 560)
    preview.show()
    total = 60
    preview.set_project(_plain_project(line_count=total, chars_per_line=4))

    # 打开：仅 current_line 附近一屏有缓存，绝不全量
    cached_after_open = len(preview._sentence_cache)
    assert 0 < cached_after_open < total * 2

    # 滚动到远处行，防抖触发（_on_viewport_settled）后新可视窗口被预热
    preview._scroll_center_line = 40.0
    preview._on_viewport_settled()
    assert (40, "cur") in preview._sentence_cache
    assert (40, "ctx") in preview._sentence_cache
    assert len(preview._sentence_cache) > cached_after_open

    # 两种字号排版同时存在，且并非同一份布局结果
    markers = {
        font_key: preview._sentence_cache[(40, font_key)]
        for font_key in ("cur", "ctx")
    }
    assert markers["cur"] is not markers["ctx"]

    # 消费端交替取当前行/上下文行时只选择对应条目，不覆盖另一种状态
    sentence = preview._project.sentences[40]
    assert preview._get_sentence_render_data(
        40, sentence, preview._fm_current, "cur"
    ) is markers["cur"]
    assert preview._get_sentence_render_data(
        40, sentence, preview._fm_context, "ctx"
    ) is markers["ctx"]
    assert preview._sentence_cache[(40, "cur")] is markers["cur"]
    assert preview._sentence_cache[(40, "ctx")] is markers["ctx"]

    # 版本校验：重复 settle 不重复渲染（两种缓存条目均原样复用）
    preview._on_viewport_settled()
    for font_key, marker in markers.items():
        assert preview._sentence_cache[(40, font_key)] is marker

    # 编辑使版本失效（含相邻依赖行）→ settle 后两种状态均按新版本重渲
    preview._invalidate_line_and_dependents(40)
    preview._on_viewport_settled()
    for font_key, marker in markers.items():
        assert preview._sentence_cache[(40, font_key)] is not marker


def test_untimed_playback_reuses_empty_index_and_only_reads_edited_line(qapp, monkeypatch):
    preview = preview_module.KaraokePreview()
    project = _project_from([_barrier_line("s") for _ in range(100)])
    preview.set_project(project)
    reads = []
    original = Sentence.global_timing_start_ms.fget

    def record(line):
        reads.append(line)
        return original(line)

    monkeypatch.setattr(Sentence, "global_timing_start_ms", property(record))
    preview.set_playing(True)
    for t in range(0, 160, 16):
        preview.set_current_time_ms(t)
    assert not reads

    line = project.sentences[40]
    line.characters[0].add_timestamp(120)
    preview._invalidate_line_and_dependents(40)
    assert preview._find_line_for_time(130) == 40
    assert len(reads) == 1 and reads[0] is line

    line.characters[0].clear_timestamps()
    preview._refresh_ruby_timing_state(40)
    assert preview._wipe_affected_lines(130, 140) == set()
    assert len(reads) == 2 and reads[1] is line


def test_switch_range_handles_ties_seeks_and_global_offset(qapp):
    preview = preview_module.KaraokePreview()
    project = _project_from([_stamped_line("s", t) for t in (100, 200, 200, 300, 400, 500)])
    preview.set_project(project)

    class IndexedOnly(list):
        def __iter__(self):
            pytest.fail("播放帧不应遍历全曲时间点")

    preview._line_switch_points = IndexedOnly(preview._line_switch_points)
    assert preview._wipe_affected_lines(0, 50) == {0, 1}
    assert preview._wipe_affected_lines(200, 199) == {0, 1, 2, 3}
    assert preview._wipe_affected_lines(200, 201) == {1, 2, 3}
    assert preview._wipe_affected_lines(500, 50) is None
    for line in project.sentences:
        line.characters[0].set_offset(500)
    preview.set_global_offset(500)
    assert preview._find_line_for_time(699) == 0
    assert preview._find_line_for_time(700) == 2


def test_follow_uses_time_order_without_reordering_lyrics(qapp):
    preview = preview_module.KaraokePreview()
    project = _project_from([_stamped_line("s", t) for t in (1000, 5000, 3000)])
    preview.set_project(project)
    assert preview._find_line_for_time(3500) == 2
    assert preview._find_line_for_time(5500) == 1
    assert preview._find_line_for_time(2400) == 0
    assert [s.global_timing_start_ms for s in project.sentences] == [1000, 5000, 3000]

    # 改轴使一行跨过其他行的起点，增量索引也要保持有序。
    ch = project.sentences[1].characters[0]
    ch.clear_timestamps()
    ch.add_timestamp(2000)
    preview._invalidate_line_and_dependents(1)
    assert preview._find_line_for_time(2400) == 1
    assert preview._find_line_for_time(5500) == 2


@pytest.mark.parametrize("first_start", [1000, 3000])
@pytest.mark.parametrize("start,end", [(3100, 4400), (4400, 3100)])
def test_overlapping_wipes_refresh_nonadjacent_rows(
    qapp, monkeypatch, first_start, start, end
):
    # 第三行起唱时第一行仍在走字。两行也可能同时起唱。
    lines = []
    for t, stop in [(first_start, 7000), (5000, 6000), (3000, 4800), (8000, 9000)]:
        line = _stamped_line("s", t)
        ch = line.characters[0]
        ch.is_sentence_end = True
        ch.set_sentence_end_ts(stop)
        lines.append(line)
    preview = preview_module.KaraokePreview()
    preview.resize(1000, 760)
    preview.set_project(_project_from(lines))
    preview.set_current_position(2, 0)
    preview.set_playing(True)
    preview.set_current_time_ms(start)
    preview.grab()
    assert preview._effective_current_line() == 2
    assert preview._row_geometries[0].layout["wipe_span"] == (first_start, 7000)
    dirty = []
    monkeypatch.setattr(preview, "update", lambda *args: dirty.append(args))
    preview.set_current_time_ms(end)
    assert len(dirty) == 1 and len(dirty[0]) == 1
    for idx in (0, 2):
        rect = preview._line_repaint_rect(idx)
        assert rect.isValid() and dirty[0][0].contains(rect)


@pytest.mark.parametrize("scroll_mode", ["auto", "never"])
def test_disjoint_wipe_regions_reproduce_full_frames(qapp, monkeypatch, scroll_mode):
    """只将请求刷新的区域画回旧帧，不能用 grab() 代替局部刷新。"""
    lines = []
    for start, stop in [(1000, 7000), (7500, 8100), (3000, 4800), (8000, 9000)]:
        line = _stamped_line("s", start)
        char = line.characters[0]
        char.set_ruby(Ruby(parts=[RubyPart("あい")]))
        char.is_sentence_end = True
        char.set_sentence_end_ts(stop)
        lines.append(line)

    preview = preview_module.KaraokePreview()
    preview.resize(840, 760)
    preview.set_project(_project_from(lines))
    preview.set_current_position(2, 0)
    preview.set_scroll_mode(scroll_mode)
    preview.set_playing(True)
    preview.set_current_time_ms(3100)
    frame = QImage(preview.size(), QImage.Format.Format_ARGB32_Premultiplied)
    preview.render(frame)
    requests = []
    monkeypatch.setattr(preview, "update", lambda *args: requests.append(args))
    for ms in (3900, 4400, 3300, 4801, 5300, 4000):
        requests.clear()
        preview.set_current_time_ms(ms)
        assert len(requests) == 1
        region = QRegion(requests[0][0])
        if ms == 3900:
            assert region.contains(preview._line_repaint_rect(0).center())
            assert region.contains(preview._line_repaint_rect(2).center())
            assert not region.contains(preview._line_repaint_rect(1).center())
        preview.render(frame, region.boundingRect().topLeft(), region)
        hits = (preview._char_hitboxes.copy(), preview._checkpoint_hitboxes.copy())
        full = QImage(frame.size(), frame.format())
        preview.render(full)
        assert frame == full
        assert hits == (preview._char_hitboxes, preview._checkpoint_hitboxes)


@pytest.mark.parametrize("show_ruby", [False, True])
@pytest.mark.parametrize("active_lines", [0, 3])
def test_reference_partial_paint_preserves_hitboxes_and_disjoint_wipes(
    qapp, monkeypatch, show_ruby, active_lines
):
    # 编辑轴短于参考轴。只有第 0、4 行参考文字在走字，第 2 行在脏区之间。
    project = _project_from([_barrier_line("s") for _ in range(active_lines)])
    sid = project.singers[0].id
    for n in range(2):
        track = LyricTrack(name=str(n))
        for i in range(5):
            start = 1000 if (n, i) in ((0, 0), (1, 4)) else 8000
            line = _stamped_line(sid, start)
            ch = line.characters[0]
            ch.set_ruby(Ruby(parts=[RubyPart("あい")]))
            ch.is_sentence_end = True
            ch.set_sentence_end_ts(start + 3000)
            track.sentences.append(line)
        project.tracks.append(track)

    view = preview_module.KaraokePreview()
    view.resize(900, 1200)
    view._reference_ruby = show_ruby
    view.set_project(project)
    view.set_scroll_mode("never")
    view.set_playing(True)
    view._scroll_to_line(2)
    view.set_current_time_ms(1400)
    frame = QImage(view.size(), QImage.Format.Format_ARGB32_Premultiplied)
    view.render(frame)
    hits = view._reference_hits.copy()
    wipes = view._reference_wipes.copy()
    assert len(hits) == 10 and set(wipes) == set(range(5))
    layouts = {
        (t.id, i): view._reference_layout(t, i)
        for t in project.tracks[1:] for i in range(5)
    }
    layout_rows = {id(layout): i for (_, i), layout in layouts.items()}
    drawn = set()
    ratio = preview_module._char_wipe_ratio

    def record(layout, idx, time):
        if id(layout) in layout_rows:
            drawn.add(layout_rows[id(layout)])
        return ratio(layout, idx, time)

    monkeypatch.setattr(preview_module, "_char_wipe_ratio", record)
    requests = []
    monkeypatch.setattr(view, "update", lambda *args: requests.append(args))
    for ms in (2700, 3500, 2200):
        drawn.clear()
        requests.clear()
        view.set_current_time_ms(ms)
        assert len(requests) == 1
        region = QRegion(requests[0][0])
        assert not region.contains(view._line_repaint_rect(2).center())
        view.render(frame, region.boundingRect().topLeft(), region)
        assert {0, 4} <= drawn and 2 not in drawn
        assert view._reference_wipes == wipes
        assert view._reference_hits == hits
        assert all(a[0] is b[0] for a, b in zip(hits, view._reference_hits))
        full = QImage(frame.size(), frame.format())
        view.render(full)
        assert frame == full

    if not active_lines:
        return
    view._invalidate_line_and_dependents(1)
    for t in project.tracks[1:]:
        for i in range(5):
            assert view._reference_layout(t, i) is layouts[t.id, i]
    view.render(frame)
    view._ensure_line_switch_points()
    active_layout = view._row_geometries[0].layout
    view._reference_ruby = not show_ruby
    view.refresh_reference_tracks()
    view.render(frame)
    assert view._row_geometries[0].layout is active_layout
    assert not view._line_switch_points_dirty
    ref = project.tracks[1]
    assert view._reference_layout(ref, 0) is not layouts[ref.id, 0]


def test_subpixel_animation_step_does_not_repaint_identical_pixels(qapp, monkeypatch):
    view = preview_module.KaraokePreview()
    view.set_project(_plain_project(10, 3))
    pitch = view._row_pitch()
    start = 2 / pitch
    view._scroll_center_line = start
    view._scroll_goal = 0
    updates = []
    monkeypatch.setattr(view, "update", lambda *args: updates.append(args))
    view._advance_scroll()
    assert 0 < view._scroll_center_line < start
    assert view._row_offset_px(0, pitch) == -2
    assert not updates


def test_vertical_scroll_reuses_horizontal_geometry_and_translates_hits(qapp):
    project = _project_from([_stamped_line("s", i * 1000) for i in range(4)])
    sid = project.singers[0].id
    ref = LyricTrack(sentences=[_stamped_line(sid, i * 1000) for i in range(4)])
    project.tracks.append(ref)
    view = preview_module.KaraokePreview()
    view.resize(900, 760)
    view.set_project(project)
    view._scroll_to_line(1)
    view.grab()
    row = view._row_geometries[1]
    other = view._reference_geometries[1, ref.id]
    before = view.editing_row_center(1)
    view._set_scroll_center(1.25)
    view.grab()
    dy = view.editing_row_center(1) - before
    assert dy < 0
    moved = view._row_geometries[1]
    moved_other = view._reference_geometries[1, ref.id]
    assert moved.markers is row.markers and moved.char_xs is row.char_xs
    assert moved_other.glyphs is other.glyphs
    assert moved.char_hits[0][0] == row.char_hits[0][0].translated(0, dy)
    assert moved.checkpoint_hits[0][0] == row.checkpoint_hits[0][0].translated(0, dy)
    assert moved_other.hits[0][0] == other.hits[0][0].translated(0, dy)


@pytest.mark.parametrize("target", [1514, 1482])
def test_short_wipe_between_poll_and_paint_is_not_skipped(qapp, monkeypatch, target):
    lines = [_stamped_line("s", ts) for ts in (1000, 3000, 1500)]
    for line, end in zip(lines, (4000, 3500, 1506)):
        char = line.characters[0]
        char.is_sentence_end = True
        char.set_sentence_end_ts(end)
    preview = preview_module.KaraokePreview()
    preview.resize(840, 760)
    preview.set_project(_project_from(lines))
    preview.set_current_position(1, 0)
    preview.set_scroll_mode("never")
    preview.set_playing(True)
    preview.set_current_time_ms(1498)
    preview.grab()
    # 绘制第一行时引擎已推进至 1508，整段短音节都处于排队期间。
    preview._current_time_ms = 1508
    requests = []
    monkeypatch.setattr(preview, "update", lambda *args: requests.append(args))
    preview.set_current_time_ms(target)
    assert requests[0][0].contains(preview._line_repaint_rect(2).center())


def test_repaint_reuses_geometry_but_refreshes_checkpoint_on_backspace(qapp):
    preview = preview_module.KaraokePreview()
    project = _project_from([_stamped_line("s", 1000)])
    preview.set_project(project)
    preview.grab()
    row = preview._row_geometries[0]
    assert row.markers[0][0][2]
    paths = preview._marker_paths.copy()
    preview.set_current_time_ms(1010)
    preview.grab()
    assert preview._row_geometries[0] is row
    assert all(preview._marker_paths[s] is path for s, path in paths.items())
    project.sentences[0].characters[0].clear_timestamps()
    preview._refresh_ruby_timing_state(0)
    preview.grab()
    assert not preview._row_geometries[0].markers[0][0][2]
    preview.set_checkpoint_markers({"cp_first_empty": "+"})
    preview.grab()
    assert preview._row_geometries[0].markers[0][0][1] == "+"


def test_font_metrics_reused_across_rows_and_reset_on_font_change(qapp):
    preview = preview_module.KaraokePreview()
    project = _plain_project(3, 8)
    preview.set_project(project)
    measure = preview._measure_char["cur"]
    assert measure.cache_info().misses == 1
    assert measure.cache_info().hits >= 23
    preview.set_font_sizes(20, 36)
    assert preview._measure_char["cur"] is not measure
    data = preview._get_sentence_render_data(0, project.sentences[0], preview._fm_current, "cur")
    assert data["char_advances"][0] == preview._fm_current.horizontalAdvance("长")
    preview.set_font_sizes(20, 36)
    assert preview._sentence_cache[(0, "cur")] is data


def test_clipped_paint_keeps_all_hitboxes_but_skips_distant_markers(qapp, monkeypatch):
    preview = preview_module.KaraokePreview()
    preview.resize(800, 520)
    line = Sentence(
        singer_id="s",
        characters=[Character(char="歌", check_count=1, singer_id="s") for _ in range(100)],
    )
    preview.set_project(_project_from([line]))
    drawn = []
    marker_path = preview._marker_path

    def record(symbol, x, y):
        drawn.append(x)
        return marker_path(symbol, x, y)

    monkeypatch.setattr(preview, "_marker_path", record)
    preview.grab()
    full_count = len(drawn)
    chars = preview._char_hitboxes.copy()
    points = preview._checkpoint_hitboxes.copy()
    assert len(chars) == len(points) == 100
    drawn.clear()
    preview.grab(QRect(320, 0, 120, preview.height()))
    assert 0 < len(drawn) < full_count < len(points)
    assert preview._char_hitboxes == chars
    assert preview._checkpoint_hitboxes == points


def test_layout_eviction_keeps_recent_rows_and_rebuilds_on_return(qapp):
    preview = preview_module.KaraokePreview()
    project = _project_from([_stamped_line("s", i * 100) for i in range(12)])
    preview.set_project(project)
    preview._sentence_cache.clear()
    preview._MAX_CACHED_LAYOUTS = 3

    def render(i):
        return preview._get_sentence_render_data(i, project.sentences[i], preview._fm_current, "cur")

    recent = render(0)
    evicted = render(1)
    render(2)
    assert render(0) is recent
    render(3)
    assert len(preview._sentence_cache) == 3
    assert (1, "cur") not in preview._sentence_cache
    assert render(0) is recent
    rebuilt = render(1)
    assert rebuilt == evicted and rebuilt is not evicted


def test_audio_duration_after_prewarm_only_refreshes_dependent_rows(qapp):
    preview = preview_module.KaraokePreview()
    project = _project_from([_stamped_line("s", 1000), _stamped_line("s", 2000)])
    preview.set_project(project)
    first = preview._sentence_cache[(0, "cur")]
    preview.set_duration(3500)
    assert preview._sentence_cache[(0, "cur")] is first
    preview._prewarm_sentence_states(1, project.sentences[1])
    assert preview._sentence_cache[(1, "cur")]["char_wipe_times"][0] == (2000, 3500)


def test_skipped_rows_share_anchors_until_an_intervening_edit(qapp):
    preview = preview_module.KaraokePreview()
    project = _project_from([
        _stamped_line("s", 100), *[_skip_line("s") for _ in range(40)], _stamped_line("s", 900)
    ])
    preview.set_project(project)
    assert preview._adjacent_anchor(0, forward=True) == 900
    assert preview._adjacent_anchor(41, forward=False) == 100
    assert preview._next_anchors[10] == 900
    assert preview._prev_anchors[30] == 100
    ch = project.sentences[20].characters[0]
    ch.check_count = 1
    preview._invalidate_line_and_dependents(20)
    assert preview._adjacent_anchor(10, forward=True) is None
    assert preview._adjacent_anchor(30, forward=False) is None
    ch.add_timestamp(500)
    preview._invalidate_line_and_dependents(20)
    assert preview._adjacent_anchor(10, forward=True) == 500
    assert preview._adjacent_anchor(30, forward=False) == 500
