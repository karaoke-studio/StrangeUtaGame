"""卡拉OK 歌词预览控件。

- 实时走字高亮 / Ruby 注音同步 / 连词平滑渲染
- 支持鼠标拖拽划词选区 + 右键菜单
- 渲染状态与 ``EditorInterface`` 通过信号耦合
"""

from __future__ import annotations

from bisect import bisect_left, bisect_right, insort
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from functools import lru_cache, partial
import math
import sys
import time
from typing import Optional

from PyQt6 import sip
from PyQt6.QtCore import QEvent, QRect, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import (
    QColor,
    QFont,
    QFontMetrics,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPaintEvent,
    QPen,
    QRegion,
    QWheelEvent,
    QWindow,
)
from PyQt6.QtWidgets import QScrollBar, QToolTip, QWidget
from qfluentwidgets import Action, RoundMenu

from strange_uta_game.backend.application.commands.sentence_snapshot import LyricSelection
from strange_uta_game.backend.domain import Character, Project, Ruby, Singer
from strange_uta_game.backend.domain.graphemes import (
    chars_to_offsets,
    offset_to_index,
    truncate_graphemes,
)
from strange_uta_game.frontend.editor.timing.singer_label import (
    draw_singer_label,
    line_singers,
    singer_label_padding,
)
from strange_uta_game.frontend.editor.trackpad import ScrollGesture, is_trackpad_scroll
from strange_uta_game.frontend.font_utils import (
    DEFAULT_FONT_FAMILY,
    ui_font,
    with_ruby_stress_fallback,
)
from strange_uta_game.frontend.key_names import format_key_for_display
from strange_uta_game.frontend.perf_log import (
    log_elapsed,
    log_slow_method,
    perf_enabled,
)
from strange_uta_game.frontend.settings.app_settings import (
    DEFAULT_SINGER_LABEL_WIDTH,
    singer_label_width,
)
from strange_uta_game.frontend.theme import theme
from strange_uta_game.frontend.ui_motion import can_animate


# ──────────────────────────────────────────────
# 卡拉OK 歌词预览
# ──────────────────────────────────────────────


def _draw_split_text(
    painter: "QPainter",
    x: int,
    baseline: int,
    ch: str,
    colors: "list[QColor]",
    y_top: int,
    y_bottom: int,
) -> None:
    """绘制文字，支持分色（split）模式。

    单色时直接 setPen+drawText，无额外开销。
    分色时对每个色带用 IntersectClip，可在已有 wipe clip 内正确工作。
    y_top/y_bottom 为本行实际墨水上下边界（屏幕坐标），由调用方按行预计算传入，
    保证同行所有字符的色带分界线位于同一视觉高度。
    """
    n = len(colors)
    if n <= 1:
        painter.setPen(colors[0] if colors else QColor("white"))
        painter.drawText(x, baseline, ch)
        return
    total_h = y_bottom - y_top
    if total_h <= 0:
        painter.setPen(colors[0])
        painter.drawText(x, baseline, ch)
        return
    for i, color in enumerate(colors):
        # 行墨水盒只决定色带分界。首尾色带覆盖字形越出测量范围的部分。
        band = painter.window()
        if i:
            band.setTop(y_top + i * total_h // n)
        if i + 1 < n:
            # QRect 包含下边界，下一带的起点只属于下一种颜色。
            band.setBottom(y_top + (i + 1) * total_h // n - 1)
        _draw_text_region(painter, x, baseline, ch, color, band)


def _draw_text_region(
    painter: QPainter, x: int, baseline: int, text: str, color: QColor, region: QRect
) -> None:
    if not region.isValid():
        return
    painter.save()
    try:
        painter.setClipRect(region, Qt.ClipOperation.IntersectClip)
        painter.setPen(color)
        painter.drawText(x, baseline, text)
    finally:
        painter.restore()


def _draw_wipe(
    painter: QPainter,
    ratio: float,
    ink_x: float,
    ink_width: float,
    draw_base: Callable[[], None],
    draw_highlight: Callable[[], None],
    *,
    snap: Callable[[float], int] = int,
) -> None:
    """墨水边界只用于计算走字位置。两侧分别绘制，避免底色透过抗锯齿边缘。"""
    if ratio >= 1.0:
        draw_highlight()
        return
    width = snap(ink_width * ratio)
    if width <= 0:
        draw_base()
        return

    # 字形的实际像素可能伸出取整后的墨水盒，外沿只受原有视口限制。
    split_x = snap(ink_x) + width
    left = painter.window()
    right = painter.window()
    left.setRight(split_x - 1)
    right.setLeft(split_x)
    for clip, draw in ((left, draw_highlight), (right, draw_base)):
        if clip.isValid():
            painter.save()
            try:
                painter.setClipRect(clip, Qt.ClipOperation.IntersectClip)
                draw()
            finally:
                painter.restore()


def _anchor_ratio(anchors: list[int], current_time: int) -> float:
    """根据锚点序列计算总 wipe 进度比例。

    anchors 形如 ``[ts_0, ts_1, ..., ts_N]``，共 N+1 个时间戳，
    把演唱划成 N 个 part 段。第 i 段区间为 ``[ts_i, ts_{i+1})``。

    返回值 = ``(i + segment_ratio) / N``，其中 i 为 current_time 落入的段索引，
    segment_ratio 为段内线性比例。clamp 到 [0.0, 1.0]。

    - ``current_time < anchors[0]`` → 0.0
    - ``current_time >= anchors[-1]`` → 1.0
    - 段时长 <= 0（异常数据）→ 该段视为瞬时完成
    - 锚点数 < 2 → 1.0（无法分段，按已完成处理；调用方负责回退）
    """
    n = len(anchors) - 1
    if n <= 0:
        return 1.0
    if current_time < anchors[0]:
        return 0.0
    if current_time >= anchors[-1]:
        return 1.0
    # 线性扫描即可（part 数极少，N <= 10 量级）
    for i in range(n):
        seg_start = anchors[i]
        seg_end = anchors[i + 1]
        if current_time < seg_end:
            seg_dur = seg_end - seg_start
            seg_ratio = (current_time - seg_start) / seg_dur if seg_dur > 0 else 1.0
            seg_ratio = max(0.0, min(1.0, seg_ratio))
            return (i + seg_ratio) / n
    return 1.0


def _anchor_segment(anchors: list[int], current_time: int) -> tuple[int, float, int]:
    """与 _anchor_ratio 同义，但返回 (段索引 i, 段内比例 seg_ratio, 段数 N)。

    - 已完成（>=anchors[-1]）→ (N-1, 1.0, N)
    - 未开始（<anchors[0]）→ (0, 0.0, N)
    - anchors 不足 2 元素 → (0, 1.0, 0)
    """
    n = len(anchors) - 1
    if n <= 0:
        return (0, 1.0, 0)
    if current_time < anchors[0]:
        return (0, 0.0, n)
    if current_time >= anchors[-1]:
        return (n - 1, 1.0, n)
    for i in range(n):
        seg_start = anchors[i]
        seg_end = anchors[i + 1]
        if current_time < seg_end:
            seg_dur = seg_end - seg_start
            seg_ratio = (current_time - seg_start) / seg_dur if seg_dur > 0 else 1.0
            seg_ratio = max(0.0, min(1.0, seg_ratio))
            return (i, seg_ratio, n)
    return (n - 1, 1.0, n)


def _anchor_part_ratio(
    anchors: list[int], current_time: int, part_ws: "Optional[list[int]]" = None
) -> float:
    """锚点轴上的整体 wipe 进度 ∈ [0,1]，段间按 ruby 部件宽度加权推进。

    part_ws 为各锚点段对应的 ruby 部件像素宽度（len == 段数 N 时启用）；
    第 i 段推进的总进度占比 = part_ws[i] / sum(part_ws)。
    部件宽度缺失或与段数不匹配时回退为各段等分（与 _anchor_ratio 等价）。
    """
    i, sr, n = _anchor_segment(anchors, current_time)
    if n <= 0:
        return 1.0
    if part_ws is not None and len(part_ws) == n:
        total = sum(part_ws)
        if total > 0:
            return (sum(part_ws[:i]) + part_ws[i] * sr) / total
    return (i + sr) / n


def _char_wipe_ratio(layout: dict, pos: int, time_ms: int) -> float:
    """主轴与参考轴共用分段锚点、逐字多拍与线性走字规则。"""
    window = layout["char_wipe_times"].get(pos)
    if window is None:
        return 0.0
    leader = layout["seg_member_to_leader"].get(pos)
    if leader is not None:
        seg = layout["seg_anchor_groups"][leader]
        ratio = _anchor_part_ratio(seg["anchors"], time_ms, seg["part_ws"])
        covered = seg["total_ink"] * ratio - seg["ink_offsets"][pos]
        width = layout["char_ink_widths"][pos]
        if covered <= 0:
            return 0.0
        return 1.0 if width <= 0 else min(1.0, covered / width)
    if pos in layout["char_part_anchors"]:
        return _anchor_ratio(layout["char_part_anchors"][pos], time_ms)
    start, end = window
    if time_ms < start or end <= start:
        return 0.0
    return min(1.0, (time_ms - start) / (end - start))


def _linear_ruby_ratio(
    windows: dict[int, tuple[int, int]], first: int, last: int, current_time: int
) -> float:
    """没有分段锚点时，注音从首字开始唱到末字结束。"""
    if first not in windows or last not in windows:
        return 0.0
    start, end = windows[first][0], windows[last][1]
    if current_time >= end:
        return 1.0
    if current_time <= start:
        return 0.0
    return (current_time - start) / (end - start)


def _piecewise_wipe_ratio(
    segments: list[tuple[int, int, float, float]], current_time: int
) -> float:
    """按分段时间轴 + 累计墨水占比返回当前 wipe 比例 ∈ [0,1]。

    每个 segment = ``(t_start, t_end, w_start, w_end)``，``w`` 为该段结束时
    累计推进的墨水占比（[0,1]，单调不减）。

    - 空 part（无墨水）：``w_start == w_end`` —— 消耗时间但不推进 wipe。
    - 段间空隙（``current_time`` 落在上一段 end 与下一段 start 之间）：
      保持上一段 ``w_end``，不推进。
    - 未开始 → 0.0；已结束 → 1.0。
    """
    if not segments:
        return 1.0
    if current_time < segments[0][0]:
        return 0.0
    if current_time >= segments[-1][1]:
        return 1.0
    last_w = 0.0
    for t0, t1, w0, w1 in segments:
        if current_time < t0:
            return last_w
        if current_time < t1:
            f = (current_time - t0) / (t1 - t0) if t1 > t0 else 1.0
            return w0 + (w1 - w0) * f
        last_w = w1
    return 1.0


def _guide_colors(colors: "list[QColor]", alpha: float) -> "list[QColor]":
    """走字预览指引：将颜色列表整体套用不透明度（分色逐色保留，仅改 alpha）。"""
    out = []
    for _c in colors:
        _cc = QColor(_c)
        _cc.setAlphaF(alpha)
        out.append(_cc)
    return out


_RUBY_UNTIMED_ALPHA = 0.30


def _foreground_alpha_for_color(
    color: QColor, foreground: QColor, background: QColor
) -> float:
    """将现有实色换算为同一前景色叠在背景上时所需的不透明度。

    非当前歌词行目前用实心灰色区分 past/future。Ruby 要继续使用纯黑/白，
    因此把该灰色投影到 ``background -> foreground`` 的颜色轴上，得到它等效的
    alpha 上限。这样只改变透明度，不引入另一套灰色。
    """
    bg = (background.redF(), background.greenF(), background.blueF())
    fg = (foreground.redF(), foreground.greenF(), foreground.blueF())
    color_alpha = color.alphaF()
    target = tuple(
        color_alpha * channel + (1.0 - color_alpha) * bg_channel
        for channel, bg_channel in zip(
            (color.redF(), color.greenF(), color.blueF()), bg
        )
    )
    axis = tuple(fg_channel - bg_channel for fg_channel, bg_channel in zip(fg, bg))
    axis_length_sq = sum(component * component for component in axis)
    if axis_length_sq <= 0.0:
        return color_alpha
    projected = sum(
        (target_channel - bg_channel) * axis_component
        for target_channel, bg_channel, axis_component in zip(target, bg, axis)
    ) / axis_length_sq
    return max(0.0, min(1.0, projected))


def _ruby_timing_chunks(
    characters: list[Character], char_indices: list[int]
) -> list[tuple[str, bool]]:
    """按 RubyPart 返回注音文本及其是否已有对应 checkpoint 时间戳。

    这里只读取现有 ``RubyPart <-> checkpoint`` 的位置对应关系，不修改领域模型：

    - ``part_idx < len(global_timestamps)`` 的 part 已打轴；
    - 没有对应时间戳的尾部 part 未打轴；
    - ``check_count == 0`` 的注音没有节奏点，整段保持未打轴态；
    - 历史脏数据中超出 ``check_count`` 的 part 也保持未打轴态。

    ``char_indices`` 可以只含一个字符，也可以是一整个连词组。后者仍按各字符
    自己的 checkpoint 归属逐 part 判断，只在显示时拼成一行。
    """
    chunks: list[tuple[str, bool]] = []
    for char_idx in char_indices:
        character = characters[char_idx]
        ruby = character.ruby
        if ruby is None:
            continue
        timed_part_count = min(
            character.check_count, len(character.global_timestamps)
        )
        for part_idx, part in enumerate(ruby.parts):
            chunks.append(
                (
                    part.text,
                    character.check_count > 0 and part_idx < timed_part_count,
                )
            )
    return chunks


def _ruby_timed_spans(
    fm: QFontMetrics, chunks: list[tuple[str, bool]]
) -> tuple[str, list[tuple[int, int]]]:
    """把注音 part 状态转换成合并文本中的已打轴水平区间。

    区间使用整串各前缀的 advance 计算，因此 ``ちょ`` 这类多码点 mora 仍是
    一个不可拆的区间；相邻已打轴区间会合并，减少重复绘制。
    """
    text = ""
    timed_spans: list[tuple[int, int]] = []
    for part_text, is_timed in chunks:
        start = fm.horizontalAdvance(text)
        text += part_text
        end = fm.horizontalAdvance(text)
        if not is_timed or end <= start:
            continue
        if timed_spans and timed_spans[-1][1] >= start:
            timed_spans[-1] = (timed_spans[-1][0], max(timed_spans[-1][1], end))
        else:
            timed_spans.append((start, end))
    return text, timed_spans


def _ruby_timed_span_maps(
    fm: QFontMetrics,
    characters: list[Character],
    linked_leader_groups: dict[int, list[int]],
    linked_non_leader: set[int],
) -> tuple[dict[int, list[tuple[int, int]]], dict[int, list[tuple[int, int]]]]:
    """按注音字体度量计算单字及连词组的静态打轴区间。"""

    char_spans: dict[int, list[tuple[int, int]]] = {}
    group_spans: dict[int, list[tuple[int, int]]] = {}

    for char_idx, character in enumerate(characters):
        if char_idx in linked_leader_groups or char_idx in linked_non_leader:
            continue
        if character.ruby and character.ruby.text:
            _, char_spans[char_idx] = _ruby_timed_spans(
                fm, _ruby_timing_chunks(characters, [char_idx])
            )
    for leader_idx, group in linked_leader_groups.items():
        if any(characters[char_idx].ruby for char_idx in group):
            _, group_spans[leader_idx] = _ruby_timed_spans(
                fm,
                _ruby_timing_chunks(characters, group),
            )
    return char_spans, group_spans


def _draw_ruby_timing_base(
    painter: QPainter,
    x: int,
    baseline: int,
    text: str,
    timed_spans: list[tuple[int, int]],
    fm: QFontMetrics,
    foreground: QColor,
    max_alpha: float,
) -> None:
    """未走字的注音按打轴状态使用 30% 或 100% 的行不透明度。"""
    max_alpha = max(0.0, min(1.0, max_alpha))
    untimed_color = QColor(foreground)
    untimed_color.setAlphaF(_RUBY_UNTIMED_ALPHA * max_alpha)
    if not timed_spans:
        painter.setPen(untimed_color)
        painter.drawText(x, baseline, text)
        return

    timed_color = QColor(foreground)
    timed_color.setAlphaF(max_alpha)
    advance = fm.horizontalAdvance(text)
    if len(timed_spans) == 1 and timed_spans[0] == (0, advance):
        painter.setPen(timed_color)
        painter.drawText(x, baseline, text)
        return

    # 按整串注音的排版位置区分已打轴和未打轴部分，避免重复叠加透明度。
    remaining = painter.window()
    for start, end in timed_spans:
        if start > 0:
            gap = QRect(remaining)
            gap.setRight(x + start - 1)
            _draw_text_region(painter, x, baseline, text, untimed_color, gap)
            remaining.setLeft(x + start)
        if end >= advance:
            _draw_text_region(painter, x, baseline, text, timed_color, remaining)
            return
        timed = QRect(remaining)
        timed.setRight(x + end - 1)
        _draw_text_region(painter, x, baseline, text, timed_color, timed)
        remaining.setLeft(x + end)
    _draw_text_region(painter, x, baseline, text, untimed_color, remaining)


def _draw_ruby_base(
    painter: QPainter,
    x: int,
    baseline: int,
    text: str,
    timed_spans: list[tuple[int, int]],
    fm: QFontMetrics,
    foreground: QColor,
    max_alpha: float,
    *,
    guide_enabled: bool,
    fallback_color: QColor,
) -> None:
    """按打轴指引总开关绘制注音底层，关闭时恢复旧版纯基色。"""
    if not guide_enabled:
        painter.setPen(fallback_color)
        painter.drawText(x, baseline, text)
        return

    _draw_ruby_timing_base(
        painter,
        x,
        baseline,
        text,
        timed_spans,
        fm,
        foreground,
        max_alpha,
    )


def _tight_ink_bounds(
    fm: QFontMetrics, text: str
) -> tuple[int, int, int | None, int | None]:
    """用一次 Qt 测量同时取得走字横向边界和行内墨水上下界。

    - ``ink_left``：墨水最左像素相对于 ``drawText(x, y, text)`` 中 ``x`` 的偏移
      （即 ``tightBoundingRect`` 的 ``x()`` 字段）。
    - ``ink_width``：墨水实际占用的水平像素宽度（即 ``tightBoundingRect.width()``）。

    Qt 的 ``tightBoundingRect`` 返回紧贴墨水的最小包围盒：
    - x 可能为负（字形墨水越过 origin 左侧，例如斜体 ``f``）；
    - width 一般 ≤ ``horizontalAdvance(text)``，但极少数斜体场景可能略大；
    - 对无字形码点（孤立的组合附加符、变体选择符等）返回 Qt 的空矩形
      **哨兵值**（x=100000）——此处归零，避免毒化连词框的墨水并集；
    - 对空白字符（U+0020 / U+3000 / NBSP / Tab）通常返回零宽 → 此处保留为 (0, 0)，
      由调用方跳过 wipe 绘制。

    注意 ``tightBoundingRect`` 在部分平台（Windows DirectWrite）**不计入
    GPOS 定位的组合附加符**（``n̩`` ``d̥`` 的下标符号、``t͡ʃ`` 的连结线都不在
    盒内）。需要含附加符的精确墨水时用 :func:`_vector_ink_bounds`。

    无高度的字形不参与整行上下界的计算。
    """
    if not text or text.isspace():
        return 0, 0, None, None
    rect = fm.tightBoundingRect(text)
    if rect.x() >= 100000 or rect.y() >= 100000:
        return 0, 0, None, None
    left, width = (rect.x(), rect.width()) if rect.width() > 0 else (0, 0)
    if rect.height() <= 0:
        return left, width, None, None
    # QRect.bottom() 含末像素，绘制时再 +1。
    return left, width, rect.top(), rect.bottom()


def _vector_ink_bounds(
    font: QFont, text: str
) -> Optional[tuple[float, float, float, float]]:
    """矢量墨水盒，相对基线的 (x, top, width, height)，包含 GPOS 组合附加符。"""
    if not text:
        return None
    path = QPainterPath()
    path.addText(0.0, 0.0, font, text)
    br = path.boundingRect()
    if br.isEmpty():
        return None
    return br.x(), br.y(), br.width(), br.height()


def _has_multicodepoint_cluster(text: str) -> bool:
    """文本是否含多码点字素簇（基字+附加符 / emoji 序列）。

    用于 ruby/标签的 IPA 字体判定：迭代 str 只得到单码点串（``len(c) > 1``
    恒 False 的死条件），必须按簇比较（审查反馈 #5）。
    """
    from strange_uta_game.backend.domain.graphemes import grapheme_count

    return grapheme_count(text) != len(text)


def _wipe_ink_bounds(fm: QFontMetrics, text: str) -> tuple[int, int]:
    """返回 wipe 使用的墨水边界；所有空白字符只占排版宽度，不参与 wipe。"""
    return _tight_ink_bounds(fm, text)[:2]


def _measure_character(
    font: QFont, fm: QFontMetrics, text: str, use_vector: bool
) -> tuple[float, int, float, float, float | None, float | None]:
    """格宽、步进和墨水边界。IPA 上下文不同，同一字符也可能需要不同的度量。"""
    advance = fm.horizontalAdvance(text)
    width = fm.averageCharWidth() if text == " " else advance
    if use_vector or (width <= 0 and text and not text.isspace()):
        ink = _vector_ink_bounds(font, text)
        if ink is not None:
            left, top, ink_width, height = ink
            # 零步进附加符和多码点簇的墨水可能超出字格。
            if width <= 0:
                width = ink_width + 2
            else:
                width = max(width, ink_width + max(0.0, left))
            return width, advance, left, ink_width, top, top + height
    return width, advance, *_tight_ink_bounds(fm, text)


def _measure_ruby_ink(
    font: QFont, fm: QFontMetrics, text: str
) -> tuple[float, float, float, float]:
    from strange_uta_game.backend.infrastructure.parsers.ipa import has_ipa_text

    if has_ipa_text(text) or _has_multicodepoint_cluster(text):
        ink = _vector_ink_bounds(font, text)
        if ink is not None:
            x, top, w, h = ink
            return x, w, top, top + h
    rect = fm.tightBoundingRect(text)
    if rect.isEmpty() or rect.x() >= 100000 or rect.y() >= 100000:
        return 0.0, 0.0, 0.0, 0.0
    return rect.x(), rect.width(), rect.top(), rect.bottom()


def _weighted_wipe_windows(
    char_widths: list[int],
    char_ink_widths: list[int],
    indices: range,
    start_ts: int,
    end_ts: int,
) -> list[tuple[int, int]]:
    """按排版像素宽度把 ``[start_ts, end_ts]`` 加权切分为逐字符 wipe 窗口。

    零墨水字符（空格 / 全角空格 / NBSP 等无渲染字符）权重为 0，得到零时长
    窗口——不占用走字时长，整段时长由可见字符按宽度瓜分；否则空格会凭排版
    宽度分走一段时间，绘制层却又因无墨水跳过它，表现为走字停顿、后续字符
    被压缩。整段全为零墨水时（理论上的全空白段）回退为排版宽度加权，保证
    各字符仍有有限时间窗口。
    """
    weights = [char_widths[ci] if char_ink_widths[ci] > 0 else 0 for ci in indices]
    total = sum(weights)
    if total <= 0:
        weights = [char_widths[ci] for ci in indices]
        total = sum(weights)
    windows: list[tuple[int, int]] = []
    cum = 0
    for w in weights:
        ratio = cum / total if total > 0 else 0.0
        next_ratio = (cum + w) / total if total > 0 else 1.0
        windows.append(
            (
                int(start_ts + (end_ts - start_ts) * ratio),
                int(start_ts + (end_ts - start_ts) * next_ratio),
            )
        )
        cum += w
    return windows


class _PreviewScrollBar(QScrollBar):
    """触控板和横向条上的滚轮都交给预览区，避免跨过滚动条时改变滚动方式。"""

    def wheelEvent(self, event: QWheelEvent | None) -> None:  # noqa: N802
        if event is None:
            return
        if self.orientation() == Qt.Orientation.Horizontal or is_trackpad_scroll(event):
            event.ignore()
        else:
            super().wheelEvent(event)

@dataclass
class _RowGeometry:
    """仅保留上一帧视口内的坐标。选中状态、颜色和走字进度仍逐帧读取。"""

    layout: dict
    placement: tuple[float, int, int, int]
    char_xs: list[float]
    char_hits: list[tuple[QRect, int, int]]
    checkpoint_hits: list[tuple[QRect, int, int, int]]
    markers: list[list[tuple[int, str, bool]]]


@dataclass
class _ReferenceGeometry:
    """可见参考行的命中区和绘制坐标。颜色和走字进度逐帧读取。"""

    layout: dict
    placement: tuple[int, int, int, int, int]
    hits: list[tuple[QRect, str, int, int]]
    glyphs: list[tuple[int, int, tuple[int, str] | None]]


class KaraokePreview(QWidget):
    """多行歌词预览，带逐字高亮、注音显示和滚动支持。

    滚动模型：_scroll_center_line 表示视口中央对应的行索引（浮点数）。
    - 自动跟随：打轴推进时自动居中当前行
    - 手动滚动：鼠标滚轮浏览，点击某行后重新居中
    - 首行居中：_scroll_center_line=0 时首行在正中央，上方留空
    """

    _MAX_CACHED_LAYOUTS = 512  # 当前行与上下文各一份，约 256 行
    _MIN_LYRIC_WIDTH = 80  # 窄窗口中，标签和页边距不能合起来占满整行

    line_clicked = pyqtSignal(int)
    checkpoint_clicked = pyqtSignal(int, int, int)  # line_idx, char_idx, checkpoint_idx
    char_edit_requested = pyqtSignal(int, int)  # line_idx, char_idx (F2 key)
    seek_to_char_requested = pyqtSignal(int, int)  # line_idx, char_idx (click)
    seek_to_checkpoint_requested = pyqtSignal(int, int ,int)  # line_idx, char_idx, checkpoint_idx (double-click)
    char_selected = pyqtSignal(int, int)  # line_idx, char_idx
    track_char_clicked = pyqtSignal(str, int, int)
    singer_change_requested = pyqtSignal(
        int, int, int, str
    )  # line_idx, start_char, end_char, singer_id
    cut_requested = pyqtSignal()
    copy_requested = pyqtSignal()
    paste_requested = pyqtSignal()
    paste_before_requested = pyqtSignal(int, int)
    delete_chars_requested = pyqtSignal(int, int, int)
    delete_chars_multi_requested = pyqtSignal(int, int, int, int)  # start_line, start_char, end_line, end_char
    singer_change_multi_requested = pyqtSignal(int, int, int, int, str)  # start_line, start_char, end_line, end_char, singer_id
    # 跨字符多选（Ctrl+左键）专用：
    singer_change_ranges_requested = pyqtSignal(object, str)  # ranges, singer_id
    selection_char_ranges_action = pyqtSignal(str, object)  # action, ranges
    delete_selection_ranges_requested = pyqtSignal(object)  # ranges
    selection_changed = pyqtSignal()  # 跨字符选区建立/变更/清除
    delete_timestamp_requested = pyqtSignal(int, int)
    insert_space_before_requested = pyqtSignal(int, int)
    insert_space_after_requested = pyqtSignal(int, int)
    merge_line_up_requested = pyqtSignal(int)
    delete_line_requested = pyqtSignal(int)
    insert_blank_line_before_requested = pyqtSignal(int)
    insert_blank_line_requested = pyqtSignal(int)
    add_checkpoint_requested = pyqtSignal(int, int)
    remove_checkpoint_requested = pyqtSignal(int, int)
    toggle_sentence_end_requested = pyqtSignal(int, int)
    toggle_needs_guide_requested = pyqtSignal(int, int)  # line_idx, char_idx
    auto_scroll_line_changed = pyqtSignal()
    user_interaction_during_auto_scroll = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._project: Optional[Project] = None
        self._current_line_idx = 0
        self._current_char_idx = 0
        self._current_checkpoint_idx: Optional[int] = None
        self._current_time_ms = 0
        self._last_requested_time_ms = 0
        self._global_offset_ms = 0
        self._duration_ms = 0  # 音频总时长（用于行尾非停顿点时的wipe右边界）
        self._visible_lines = 7  # 视口内可见行数（决定行高）
        self._reference_tracks = []
        self._overlay_bottom = 0
        self._reference_hits = []
        self._reference_wipes = {}
        self._reference_geometries: dict[tuple[int, str], _ReferenceGeometry] = {}
        self._reference_ruby = False
        # 可见行数下限：常规 3 行；双谱模式下时间轴占用翻倍，经
        # set_min_visible_lines(1) 放宽到单行（EditorInterface 协商让位时切换）
        self._min_visible_lines = 3
        self._scroll_center_line: float = 0.0  # 视口中央对应的行索引
        self._scroll_goal = 0.0
        self._scroll_velocity = 0.0  # 行/秒
        self._scroll_last_tick: float | None = None
        self._scroll_window: QWindow | None = None
        self._scroll_timer = QTimer(self)
        self._scroll_timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._scroll_timer.timeout.connect(self._advance_scroll)
        self._checkpoint_hitboxes: list = []  # [(QRect, line_idx, char_idx, cp_idx)]
        self._char_hitboxes: list = []  # [(QRect, line_idx, char_idx)]
        self._row_geometries: dict[int, _RowGeometry] = {}
        self.setMinimumHeight(400)
        self.setMouseTracking(True)

        # 音频引擎引用（用于 paintEvent 主动拉取高精度时间）
        self._audio_engine = None

        # 划词选中状态
        self._focus_line_idx: int = -1
        self._focus_char_idx: int = -1
        self._focus_line_range_end: int = -1
        self._focus_char_range_end: int = -1
        # 只有用户显式划选/点选后的 legacy 选区才能并入 Ctrl 扩展选区；
        # set_project 的初始光标和纯键盘导航不算“已选中”。
        self._focus_explicit: bool = False
        self._focus_dragging: bool = False
        self._shift_dragging: bool = False

        # 跨字符选区（Ctrl+左键）。None = 使用上面的单段焦点选区（原始行为，
        # 单行/跨行划选都走这条路径）；非 None = 由若干不相邻字符组成的集合，
        # 仅保存被选中的字符对象，供“不涉及字符增减”的批量操作使用。
        self._ext_selection_chars: Optional[set[tuple[int, int]]] = None

        # 扩展选区里“最后选中”的字符。C 类操作退出跨字符选区时保留它，
        # 作为后续单字/单行操作的落点。
        self._last_selected_char: Optional[tuple[int, int]] = None

        # 右键 C 类动作执行前的可选守卫（由 EditorInterface 注入）。
        # 返回 False 表示当前不能执行（如注音分析忙碌），preview 不清选区。
        self._c_class_action_guard = None

        # Ctrl+左键手势状态：按下时只记锚点，拖动中仅预览，松开才提交。
        self._ctrl_sel_active: bool = False
        self._ctrl_sel_anchor: Optional[tuple[int, int]] = None
        self._ctrl_sel_extent: Optional[tuple[int, int]] = None
        self._ctrl_sel_press_pos: Optional[tuple[int, int]] = None
        self._ctrl_sel_moved: bool = False
        # Ctrl+左键按在空白处：本次释放不触发普通单击逻辑
        self._suppress_left_release: bool = False

        self._disable_click_jump: bool = False  # 禁用单击跳转
        self._disable_click_recenter: bool = False  # 禁用点击/双击时居中到目标行
        self._suppress_click_recenter: bool = False  # 瞬态：点击/双击处理窗口内抑制居中
        self._hide_hitbox_highlights: bool = False  # 隐藏 current/focus 域 hitbox 高亮

        # 单击/双击处理：快照机制
        # 单击时锁定 hitbox 快照，双击时使用快照判断，避免居中导致 hitbox 变化
        self._pending_click: Optional[dict] = None  # 按下时记录的待处理点击
        self._click_snapshot: Optional[dict] = None  # 单击后保存的快照（用于双击判断）
        self._double_click_handled: bool = False  # 双击已处理标志，防止 Release #2 触发单击逻辑
        self._click_timer = QTimer(self)
        self._click_timer.setSingleShot(True)
        self._click_timer.setInterval(300)  # 双击间隔
        self._click_timer.timeout.connect(self._clear_click_snapshot)
        self._press_pos: Optional[tuple] = None  # 鼠标按下位置 (x, y)
        self._CLICK_MOVE_THRESHOLD = 5  # 像素级防抖阈值：移动超过此距离视为划词

        self._drag_scroll_timer = QTimer(self)
        self._drag_scroll_timer.setInterval(50)
        self._drag_scroll_timer.timeout.connect(self._on_drag_scroll_tick)
        self._drag_scroll_direction: int = 0  # -1=上, 0=无, 1=下
        self._drag_scroll_mouse_y: int = 0

        # 视口稳定防抖：滚动中心变化后延迟触发「重算横向滚动条范围 + 预热
        # 可视窗口」。滚动中每帧重算会在未缓存行上触发整段渲染（卡顿源）。
        self._viewport_settle_timer = QTimer(self)
        self._viewport_settle_timer.setSingleShot(True)
        self._viewport_settle_timer.setInterval(120)
        self._viewport_settle_timer.timeout.connect(self._on_viewport_settled)

        # 缓存字体和 QFontMetrics，避免每帧重建
        self._font_current = ui_font(22, QFont.Weight.Bold)
        self._font_context = ui_font(18)
        self._font_ruby = with_ruby_stress_fallback(ui_font(10))
        self._font_checkpoint = self._build_checkpoint_font(8)
        self._font_line_number = ui_font(10)
        self._fm_current = QFontMetrics(self._font_current)
        self._fm_context = QFontMetrics(self._font_context)
        self._fm_ruby = QFontMetrics(self._font_ruby)
        self._fm_checkpoint = QFontMetrics(self._font_checkpoint)
        self._fm_line_number = QFontMetrics(self._font_line_number)
        self._reset_text_metrics()
        self._line_number_margin = 45  # 行号左侧区域宽度
        # 软件设置只决定没有单独选择过的轴（含新项目）的默认值。
        self._show_singer_labels = True
        self._singer_labels_visible = True
        self._singer_label_width = DEFAULT_SINGER_LABEL_WIDTH
        self._singer_label_hits: list[tuple[QRect, tuple[Singer, ...]]] = []
        self._ruby_spacing = 4  # Ruby与主文字的垂直间距
        self._line_height_factor = 1.20
        self._cp_spacing = 4  # 节奏点标记顶端与整行 ink 底部的垂直间距
        # 节奏点字形墨水顶端/底端相对 baseline 的 y（top 通常为负，bottom 通常 ≥0）。
        # 用于把所有 marker 的视觉顶端统一锚定到 (_line_ink_bottom + cp_spacing)，
        # 与 fm 的 ascent 解耦，避免 cp_spacing=0 时仍残留 fm.ascent 与字形顶之间的"空白冠"。
        # bottom 用于高亮/选中矩形扩展到最大 marker ink 底端。
        self._marker_glyph_top = 0
        self._marker_glyph_bottom = 0

        # 歌词对齐方式："left" / "center" / "right"
        self._alignment: str = "center"
        self._alignment_margin: int = 168  # 左/右对齐时的页边距(px)

        # Checkpoint 标记字符（可配置）
        self._checkpoint_markers: dict[str, str] = {
            "cp_first_timed": "▶",
            "cp_first_empty": "▷",
            "cp_multi_timed": "▮",
            "cp_multi_empty": "▯",
            "cp_sentence_end_timed": "●",
            "cp_sentence_end_empty": "○",
        }

        # 导唱待办标记（半透明红色叠加在字符左上角，符号与字号可配置）
        self._needs_guide_symbol: str = "✚"
        self._needs_guide_size: int = 12
        self._font_needs_guide = ui_font(self._needs_guide_size, QFont.Weight.Bold)
        self._fm_needs_guide = QFontMetrics(self._font_needs_guide)

        # 逐句渲染数据缓存（避免每帧重复计算）
        # 每行有自己的版本号，只有数据改变的行才重新计算
        # 同一行的当前行/上下文行字号不同，必须各自保留一份排版结果；两条
        # 预热路径共同填充这里，绘制时再按现场视觉状态选择对应条目。
        self._sentence_cache: OrderedDict[tuple[int, str], dict] = OrderedDict()
        self._line_versions: dict = {}  # line_idx -> version
        self._global_version: int = 0  # 全局版本号，用于字体变化等全局刷新
        self._is_playing: bool = False
        # 打轴指引总开关：控制正文走字预览及注音打轴状态（默认开，
        # 实际值在应用设置时经 set_preview_guide_enabled 覆盖）。
        self._preview_guide_enabled: bool = True
        self._guide_prev_alpha: float = 1.0       # 上一个打的字不透明度
        self._guide_curr_alpha: float = 0.5       # 正在打的字不透明度
        self._guide_next_alpha: float = 0.2       # 下一个要打的字不透明度
        self._guide_prev_enabled: bool = True
        self._guide_curr_enabled: bool = True
        self._guide_next_enabled: bool = True
        self._auto_scroll_enabled: bool = True  # 自动滚动开关，特殊场景可关闭
        self._auto_scroll_suspended: bool = False  # 用户交互后挂起自动滚动
        self._scroll_mode: str = "auto"  # auto / always / never
        self._last_auto_scroll_line_idx: int = -1  # 上次自动滚动到的行（与 _current_line_idx 独立）
        self._line_switch_points: list[tuple[int, int]] = []  # [(switch_ms, line_idx)]
        self._line_start_times: list[int | None] = []  # 行号 → 已索引的时间，供局部改轴
        self._dirty_switch_lines: set[int] = set()
        self._next_anchors: dict[int, int | None] = {}
        self._prev_anchors: dict[int, int | None] = {}
        self._line_switch_points_dirty: bool = False  # 编辑后置脏，待下次使用前重建
        self._current_switch_idx: int = 0  # 当前快照位置
        self._SCROLL_SCALE = 1000  # 滚动条精度缩放因子（1行=1000单位）

        self._trackpad = ScrollGesture()

        # 右侧纵向滚动条，用于快速浏览整个歌词预览
        self._scrollbar = _PreviewScrollBar(Qt.Orientation.Vertical, self)
        self._scrollbar.setVisible(False)
        self._scrollbar.sliderPressed.connect(self._take_over_scroll)
        self._scrollbar.valueChanged.connect(self._on_scrollbar_changed)
        self._scrollbar.setSingleStep(self._SCROLL_SCALE)      # 点击箭头 = 1行
        self._scrollbar.setPageStep(self._SCROLL_SCALE * 5)     # 点击轨道 = 5行
        self._SCROLLBAR_WIDTH = 14

        # 内容超宽时可用双指横滑或 Alt+滚轮浏览长行。
        self._horizontal_scrollbar = _PreviewScrollBar(
            Qt.Orientation.Horizontal, self
        )
        self._horizontal_scrollbar.setVisible(False)
        self._horizontal_scrollbar.setSingleStep(40)
        self._horizontal_scrollbar.valueChanged.connect(
            self._on_horizontal_scrollbar_changed
        )
        self._HORIZONTAL_SCROLLBAR_HEIGHT = 14
        self._horizontal_max_shift = 0
        self._horizontal_layout_dirty = True
        # 横向滚动条范围只按可视窗口计算；滚动中心变化后防抖补算
        self._viewport_calc_center: float = -1.0

        # 监听主题变化，触发重绘
        theme.changed.connect(self.update)

        # 初始化 marker 字形顶端缓存
        self._recompute_marker_glyph_top()

    def _reset_text_metrics(self) -> None:
        """每种字体有独立的有界缓存，切换字体时整体替换，不持有控件或项目。"""
        # 非编辑轴与注音同字号，测量、排版和点击区域随注音设置一同更新。
        self._font_reference = self._font_ruby
        self._fm_reference = self._fm_ruby
        self._measure_char = {
            key: lru_cache(maxsize=4096)(partial(_measure_character, font, fm))
            for key, font, fm in (
                ("cur", self._font_current, self._fm_current),
                ("ctx", self._font_context, self._fm_context),
                ("ref", self._font_reference, self._fm_reference),
            )
        }
        self._measure_ruby_ink = lru_cache(maxsize=2048)(
            partial(_measure_ruby_ink, self._font_ruby, self._fm_ruby)
        )
        self._ruby_advance = lru_cache(maxsize=2048)(self._fm_ruby.horizontalAdvance)

    @staticmethod
    def _build_checkpoint_font(cp_size: int) -> QFont:
        """构造节奏点标记字体（微软雅黑，整数点字号）。

        节奏点符号 ``▶▷▮▯``（三角形/方块类）微软雅黑不含，Qt 逐字 fallback 到 MS UI
        Gothic / Segoe UI Symbol；停顿点 ``●○`` 由常用中文字体直接覆盖。那些老式
        fallback 字体在小字号带内嵌点阵（embedded
        bitmap），``drawText`` 走点阵 strike 时顶端一行像素会残缺（实测 12px 犯、
        13px 好）。本类对 marker 一律改用 ``QPainterPath`` 矢量轮廓填充绘制
        （见 _marker_path / paintEvent），从构造上绕开点阵，无需在字号上做手脚。
        """
        return ui_font(cp_size)

    def _marker_path(self, ch: str, x: float, baseline_y: float) -> QPainterPath:
        """返回 marker 字符在 (x, baseline_y) 处的矢量轮廓路径。

        ``addText`` 经字体合并取到 fallback 字体（MS UI Gothic/Segoe UI Symbol）的
        **轮廓**而非点阵 strike，``fillPath`` 填充必然得到完整字形——根治"marker
        自身画不全（顶端残缺）"。
        """
        path = self._marker_paths.get(ch)
        if path is None:
            path = QPainterPath()
            path.addText(0.0, 0.0, self._font_checkpoint, ch)
            self._marker_paths[ch] = path
        return path.translated(x, baseline_y)

    def _recompute_marker_glyph_top(self):
        """计算所有 marker 字形相对 baseline 的统一墨水上下边界（矢量精确）。

        直接取 ``QPainterPath.addText`` 的 ``boundingRect``：矢量包围盒与 DPR、
        点阵 strike 完全无关，且与实际 ``fillPath`` 绘制同源，positioning 与渲染
        天然一致。取所有 marker 字符的 top 最小（最高）、bottom 最大（最低）。

        绘制时用：

            marker_y(baseline) = _line_ink_bottom + cp_spacing - _marker_glyph_top
            marker 视觉顶端     = _line_ink_bottom + cp_spacing

        只在字体/marker 字符变化时重算一次，paint 路径零额外开销。
        """
        # 字体或符号变动才重新排字。整屏节奏点共享原点轮廓与步进宽度。
        self._marker_paths: dict[str, QPainterPath] = {}
        self._marker_widths = {
            ch: self._fm_checkpoint.horizontalAdvance(ch)
            for ch in set(self._checkpoint_markers.values())
        }

        top_min = 0.0
        bottom_max = 0.0
        any_char = False
        for char_str in set(self._checkpoint_markers.values()):
            if not char_str:
                continue
            br = self._marker_path(char_str, 0.0, 0.0).boundingRect()
            if br.isEmpty():
                continue
            top = br.top()       # 相对 baseline，负=上方
            bottom = br.bottom()
            if not any_char:
                top_min, bottom_max, any_char = top, bottom, True
            else:
                top_min = min(top_min, top)
                bottom_max = max(bottom_max, bottom)

        if any_char:
            # 顶端向下取整（更靠上、不切顶），底端向上取整放大包络
            self._marker_glyph_top = math.floor(top_min)
            self._marker_glyph_bottom = math.ceil(bottom_max)
        else:
            fm = self._fm_checkpoint
            self._marker_glyph_top = -fm.ascent()
            self._marker_glyph_bottom = fm.descent()

    def set_playing(self, playing: bool):
        """由外部同步播放状态，用于决定 paintEvent 是否旁路缓存。"""
        was_playing = self._is_playing
        self._is_playing = bool(playing)
        if playing:
            self._ensure_line_switch_points()
        if was_playing != self._is_playing:
            self._mark_horizontal_layout_dirty()
            self.update()

    def _build_line_switch_points(self):
        """构建换行时间点快照，记录每个时间点应切换到哪一行。"""
        self._next_anchors.clear()
        self._prev_anchors.clear()
        self._line_switch_points = []
        self._line_start_times = []
        self._dirty_switch_lines.clear()
        self._line_switch_points_dirty = False
        self._current_switch_idx = 0
        if not self._project or not self._project.sentences:
            return
        for idx, sentence in enumerate(self._project.sentences):
            ts = sentence.global_timing_start_ms
            self._line_start_times.append(ts)
            if ts is not None:
                self._line_switch_points.append((ts, idx))
        self._line_switch_points.sort()

    def _ensure_line_switch_points(self) -> None:
        """空快照也有效。逐字打轴只更新改动行，结构或偏移变化再全量重建。"""
        if not self._line_switch_points_dirty:
            return
        sentences = self._project.sentences if self._project else ()
        dirty = self._dirty_switch_lines
        if (
            not dirty
            or len(sentences) != len(self._line_start_times)
            or len(dirty) > 64  # 批量改轴时避免在有序列表中反复搬移元素
        ):
            self._build_line_switch_points()
            return
        points = self._line_switch_points
        for idx in dirty:
            old = self._line_start_times[idx]
            new = sentences[idx].global_timing_start_ms
            if old == new:
                continue
            if old is not None:
                points.pop(bisect_left(points, (old, idx)))
            if new is not None:
                insort(points, (new, idx))
            self._line_start_times[idx] = new
        dirty.clear()
        self._line_switch_points_dirty = False

    def _invalidate_switch_points(self) -> None:
        self._line_start_times.clear()
        self._dirty_switch_lines.clear()
        self._line_switch_points_dirty = True

    def _invalidate_switch_line(self, idx: int) -> None:
        self._dirty_switch_lines.add(idx)
        self._line_switch_points_dirty = True

    def character_global_rect(self, line_idx: int, char_idx: int) -> QRect | None:
        """F2 注音窗锚定在滚动结束时的字符位置。"""
        if self.finish_scroll():
            self.repaint()
        for rect, hit_line, hit_char in self._char_hitboxes:
            if hit_line == line_idx and hit_char == char_idx:
                return QRect(self.mapToGlobal(rect.topLeft()), rect.size())
        return None

    def set_disable_click_jump(self, disable: bool):
        """设置是否禁用单击跳转功能。"""
        self._disable_click_jump = bool(disable)

    def set_disable_click_recenter(self, disable: bool):
        """设置是否禁用点击/双击时居中到目标行（不影响播放自动滚动与键盘导航）。"""
        self._disable_click_recenter = bool(disable)

    def set_hide_hitbox_highlights(self, hide: bool):
        """设置是否隐藏 current 域和 focus 域 hitbox 高亮。
        启用时仅在拖拽多选过程中绘制 focus 域高亮。
        """
        self._hide_hitbox_highlights = bool(hide)
        self.update()

    def set_preview_guide_enabled(self, enabled: bool):
        """设置打轴指引总开关（正文走字预览与注音打轴状态）。"""
        self._preview_guide_enabled = bool(enabled)
        self.update()

    def set_preview_guide_config(
        self,
        prev_alpha: float,
        curr_alpha: float,
        next_alpha: float,
        prev_enabled: bool,
        curr_enabled: bool,
        next_enabled: bool,
    ):
        """设置走字预览指引的逐群不透明度和开关。"""
        self._guide_prev_alpha = float(prev_alpha)
        self._guide_curr_alpha = float(curr_alpha)
        self._guide_next_alpha = float(next_alpha)
        self._guide_prev_enabled = bool(prev_enabled)
        self._guide_curr_enabled = bool(curr_enabled)
        self._guide_next_enabled = bool(next_enabled)
        self.update()

    def set_auto_scroll_enabled(self, enabled: bool):
        """设置是否启用自动滚动功能。特殊场景可关闭。"""
        self._auto_scroll_enabled = bool(enabled)
        self._mark_horizontal_layout_dirty()
        self.update()

    def set_scroll_mode(self, mode: str):
        """设置滚动模式：auto（操作后挂起 6 秒）/ always（始终滚动）/ never（不滚动）。"""
        self._scroll_mode = mode
        if mode == "never":
            self._auto_scroll_enabled = False
        else:
            self._auto_scroll_enabled = True
            if mode == "always":
                self._auto_scroll_suspended = False
        self._mark_horizontal_layout_dirty()
        self.update()

    def _suspend_auto_scroll(self):
        """用户交互时挂起自动滚动，通知外部停止 cooldown timer。"""
        if self._scroll_mode == "always":
            return
        self._auto_scroll_suspended = True
        self._mark_horizontal_layout_dirty()
        self.user_interaction_during_auto_scroll.emit()

    def resume_auto_scroll(self):
        """恢复自动滚动：将视口同步到当前播放行（不改变编辑光标）。"""
        self._auto_scroll_suspended = False
        self._mark_horizontal_layout_dirty()
        if self._last_auto_scroll_line_idx >= 0:
            self._scroll_to_line(self._last_auto_scroll_line_idx, animate=True)
        self.update()

    def set_duration(self, duration_ms: int):
        """设置音频总时长（用于行尾非停顿点时的wipe右边界）"""
        if duration_ms == self._duration_ms:
            return
        self._duration_ms = duration_ms
        # 音频常在首屏预热后才加载完成。仅重排依赖音频时长的行。
        for key, entry in list(self._sentence_cache.items()):
            if entry["uses_duration"]:
                del self._sentence_cache[key]
        self.update()

    def refresh_reference_tracks(self):
        """只变更可见轴或顺序时，保留编辑轴的光标、框选和播放跟随状态。"""
        project = self._project
        visible_singer_labels = self.singer_labels_visible_for(
            project.active_track if project is not None else None
        )
        if visible_singer_labels != self._singer_labels_visible:
            self._singer_labels_visible = visible_singer_labels
            self._mark_horizontal_layout_dirty()
        self._reference_tracks = [
            t for t in project.tracks if t.visible and t.id != project.active_track_id
        ]
        self._reference_hits.clear()
        self._reference_wipes.clear()
        self._reference_geometries.clear()
        self._char_hitboxes.clear()
        self._checkpoint_hitboxes.clear()
        self._singer_label_hits.clear()
        self._row_geometries.clear()
        self._scroll_to_line(min(self._scroll_target_line, max(0, self._preview_rows() - 1)))
        # 显隐、排序和参考注音设置都不影响编辑轴的排版和换行时间索引。
        for key in list(self._sentence_cache):
            if key[1].startswith("ref:"):
                del self._sentence_cache[key]
        self._recompute_visible_lines()
        self._sync_scrollbar_to_scroll_center()
        self.request_repaint()

    def set_project(self, project: Project):
        self._project = project
        self._singer_labels_visible = self.singer_labels_visible_for(
            getattr(project, "active_track", None) if project is not None else None
        )
        self._click_timer.stop()
        self._pending_click = None
        self._click_snapshot = None
        self._char_hitboxes = []
        self._checkpoint_hitboxes = []
        self._singer_label_hits.clear()
        self._reference_hits = []
        self._reference_wipes = {}
        self._reference_geometries.clear()
        self._last_auto_scroll_line_idx = -1
        had_refs = bool(self._reference_tracks)
        self._reference_tracks = [
            t for t in getattr(project, "tracks", ()) if t.visible and t.id != project.active_track_id
        ]
        self._stop_scroll()
        # 预热和横向滚动范围都从新轴的目标行开始，避免先测量旧轴位置或首屏。
        saved_line = project.active_track.cursor[0] if isinstance(project, Project) else 0
        self._current_line_idx = (
            max(0, min(saved_line, len(project.sentences) - 1)) if project else 0
        )
        self._current_char_idx = 0
        self._current_checkpoint_idx = None
        self._scroll_center_line = float(self._current_line_idx)
        self._sentence_cache.clear()
        self._line_versions.clear()
        self._row_geometries.clear()
        # focus 域默认值：首个非空行的首字符。空项目保持 -1。
        # focus 是用户视觉/操作真理来源（点字符/拖选/纯←→），与 current（cp 域反馈）独立。
        self._focus_line_idx = -1
        self._focus_char_idx = -1
        self._focus_line_range_end = -1
        self._focus_char_range_end = -1
        self._focus_explicit = False
        self._focus_dragging = False
        self._ext_selection_chars = None
        self._last_selected_char = None
        self._reset_ctrl_selection_gesture()
        self._suppress_left_release = False
        self._build_line_switch_points()
        if self._reference_tracks or had_refs:
            self._recompute_visible_lines()
        else:
            self._update_scrollbar_range()
            self._mark_horizontal_layout_dirty()
            self._update_horizontal_scrollbar_range()
        if project and project.sentences:
            for idx, sentence in enumerate(project.sentences):
                if sentence.characters:
                    self._focus_line_idx = idx
                    self._focus_char_idx = 0
                    self._focus_line_range_end = idx
                    self._focus_char_range_end = 0
                    break
            # 同步只预热一屏，剩余分批补齐。
            self._start_prewarm()
        self._sync_scrollbar_to_scroll_center()
        self.request_repaint()

    def set_focus_position(self, line_idx:int = 0,char_idx: int = 0):
        # 用于打轴状态下更新foucs
        # 焦点移动意味着用户已离开跨字符选区（点击/键盘/打轴推进/结构编辑），
        # 扩展选区在此统一失效；原始单段选区仍按既有字段工作。
        if self._ext_selection_chars is not None or self._ctrl_sel_active:
            self.clear_extended_selection()
        new_line = float(line_idx)
        # 快路径：视口已居中且行/字符均未变化时仅刷新 focus 域
        # （行号对行号、字符号对字符号，此前曾错位比较导致 focus 行域残留旧值）
        if (new_line == self._scroll_target_line
                and line_idx == self._current_line_idx
                and char_idx == self._current_char_idx):
            self._focus_line_idx = line_idx
            self._focus_char_idx = char_idx
            self._focus_line_range_end = line_idx
            self._focus_char_range_end = char_idx
            self._focus_explicit = False
            self.request_repaint()
            return
        self._focus_line_idx = line_idx
        self._focus_char_idx = char_idx
        self._focus_line_range_end = line_idx
        self._focus_char_range_end = char_idx
        self._focus_explicit = False
        if self._is_playing:
            self._warm_nearby_cache(budget=2)
        self.request_repaint()

    @staticmethod
    def _timing_char_in_line(sentence) -> int:
        """选中的节奏点在该行的字符序号；不在该行时返回 -1。"""
        for char_idx, ch in enumerate(sentence.characters):
            cp_idx = ch.selected_checkpoint_idx
            if cp_idx is not None:
                return char_idx if cp_idx < ch.total_timing_points else -1
        return -1

    def timing_position(self) -> Optional[tuple[int, int]]:
        """选中的节奏点所在的 (line_idx, char_idx)；没有时返回 None。"""
        selection = self._project.get_selected_checkpoint() if self._project else None
        if selection is not None:
            line_idx, char_idx, cp_idx = selection
            char = self._project.sentences[line_idx].characters[char_idx]
            if 0 <= cp_idx < char.total_timing_points:
                return line_idx, char_idx
        return None

    def set_current_position(self, line_idx: int, char_idx: int = 0):
        """更新当前行（放大显示的行）和该行的字符，并居中滚动。"""
        if line_idx == self._current_line_idx:
            self._current_char_idx = char_idx
            self.request_repaint()
            return
        self._current_line_idx = line_idx
        self._current_char_idx = char_idx
        self._mark_horizontal_layout_dirty()
        # 播放中：视口居中受滚动模式/挂起状态管控（set_current_time_ms 统一负责视口）
        # 非播放（手动导航）：始终居中
        if not self._is_playing or (self._auto_scroll_enabled and not self._auto_scroll_suspended):
            self.scroll_current_line_to_center()
        # 行切换时重新锚定预热中心（仅播放期间）
        if self._is_playing:
            self._warm_nearby_cache(budget=2)
        self.request_repaint()

    def scroll_current_line_to_center(self):
        """点击时按用户设置决定是否居中，键盘导航和打轴不受影响。"""
        if not self._suppress_click_recenter:
            self._scroll_to_line(self._current_line_idx, animate=True)

    def is_multi_line_selection(self) -> bool:
        """原始单段选区是否跨行（扩展选区返回 False，见 is_extended_selection）。"""
        sel = self._legacy_normalized_selection()
        return sel is not None and sel[0] != sel[2]

    def is_extended_selection(self) -> bool:
        """是否存在 Ctrl 跨字符多选（与原始单段划选互斥）。"""
        return self._ext_selection_chars is not None

    def get_normalized_selection(self):
        """返回原始单段选区 (start_line, start_char, end_line, end_char) 闭区间，或 None。

        扩展选区（Ctrl 多选）没有单段等价表示，返回 None；调用方应改用
        :meth:`get_selected_char_ranges` / :meth:`get_selected_text`。
        """
        if self._ext_selection_chars is not None:
            return None
        return self._legacy_normalized_selection()

    def _legacy_normalized_selection(self):
        """原始单段选区的规范化结果（忽略扩展选区）。"""
        if self._focus_line_idx < 0 or self._focus_char_idx < 0 or self._focus_line_range_end < 0:
            return None
        if self._focus_line_idx < self._focus_line_range_end:
            return (
                self._focus_line_idx,
                self._focus_char_idx,
                self._focus_line_range_end,
                self._focus_char_range_end,
            )
        elif self._focus_line_idx > self._focus_line_range_end:
            return (
                self._focus_line_range_end,
                self._focus_char_range_end,
                self._focus_line_idx,
                self._focus_char_idx,
            )
        else:
            lo = min(self._focus_char_idx, self._focus_char_range_end)
            hi = max(self._focus_char_idx, self._focus_char_range_end)
            return (self._focus_line_idx, lo, self._focus_line_idx, hi)

    # ── 跨字符多选（Ctrl+左键） ──────────────────────────────

    def select_all_lyrics(self) -> int:
        """选中全部歌词字符（Ctrl+A），返回选中的字符数。

        选区是“首个非空行首字 → 最后一个非空行末字”的连续单段范围，
        与鼠标跨行划选同构：``get_selected_char_ranges`` / 复制 / 删除 /
        注音分析等既有选区操作无需特判。空工程或全空行返回 0。
        """
        if not self._project or not self._project.sentences:
            return 0
        first_line = -1
        last_line = -1
        last_char = -1
        total_chars = 0
        for line_idx, sentence in enumerate(self._project.sentences):
            count = len(sentence.characters)
            if count <= 0:
                continue
            if first_line < 0:
                first_line = line_idx
            last_line = line_idx
            last_char = count - 1
            total_chars += count
        if first_line < 0 or total_chars <= 0:
            return 0
        self._ext_selection_chars = None
        self._last_selected_char = None
        self._reset_ctrl_selection_gesture()
        self._set_legacy_selection_range(first_line, 0, last_line, last_char)
        self.update()
        self.selection_changed.emit()
        return total_chars

    def collapse_selection_for_navigation(self) -> None:
        """普通方向键从选区首字移动。Ctrl 多选仍沿用最近一次的焦点。"""
        if self.clear_extended_selection() or not self._focus_explicit:
            return
        selection = self.get_normalized_selection()
        if selection is not None and selection[:2] != selection[2:]:
            self.set_focus_position(*selection[:2])

    def selection_extent(self) -> tuple[int, int]:
        """Shift 移动的是选区终点。多处点选后从最后选中的字重新起选。"""
        if self._ext_selection_chars:
            return self._last_selected_char or max(self._ext_selection_chars)
        if self._focus_line_range_end < 0:
            return self._current_line_idx, self._current_char_idx
        return self._focus_line_range_end, self._focus_char_range_end

    def extend_selection_to(self, line_idx: int, char_idx: int, *, dragging: bool = False) -> None:
        """保留最初按下的字，允许终点越过起点后反向选择。"""
        self._click_timer.stop()
        self._click_snapshot = None
        if self.is_extended_selection():
            self.collapse_extended_selection_to_last()
        anchor = self._focus_line_idx, self._focus_char_idx
        if anchor[0] < 0:
            anchor = self._current_line_idx, self._current_char_idx
        target = line_idx, char_idx
        self._set_legacy_selection_range(*anchor, *target)
        if dragging:
            self._stop_scroll()
            self._focus_dragging = True
        else:
            self._sync_selection_start(*min(anchor, target))
            self._reveal_selection_end(line_idx, char_idx)
        self.update()

    def _reveal_selection_end(self, line_idx: int, char_idx: int) -> None:
        """键盘扩选时，按滚动动画的目标位置判断终点是否可见。"""
        pitch = self._row_pitch()
        y = self._row_origin() + self._editing_offset() + (line_idx - self._scroll_target_line) * pitch
        half = min(pitch, self._editing_height()) / 2
        bottom = self.height() - (self._HORIZONTAL_SCROLLBAR_HEIGHT if self._horizontal_scrollbar.isVisible() else 0)
        if y - half < self._overlay_bottom or y + half > bottom:
            self._scroll_to_line(line_idx, animate=True)

        if self._horizontal_layout_dirty or self._viewport_calc_center != self._scroll_target_line:
            self._update_horizontal_scrollbar_range()
        bar = self._horizontal_scrollbar
        if not bar.isVisible():
            return
        left, right = self._text_area_bounds()
        current = line_idx == self._effective_current_line()
        layout = self._get_sentence_render_data(
            line_idx, self._project.sentences[line_idx],
            self._fm_current if current else self._fm_context, "cur" if current else "ctx",
        )
        x = self._line_start_x(layout["total_text_width"], left, right) + self._horizontal_shift()
        widths = layout["char_widths"]
        # 停顿点另占宽度，按预览布局计入前面各字的实际宽度。
        x += sum(widths[:char_idx])
        x += sum(w for i, w in layout["end_sentence_w"].items() if i < char_idx)
        if x < left:
            bar.setValue(bar.value() + math.floor(x - left))
        elif x + widths[char_idx] > right:
            bar.setValue(bar.value() + math.ceil(x + widths[char_idx] - right))

    def selection_for_undo(self) -> LyricSelection | None:
        """单字沿用光标位置，只有多字选区需要单独保存。"""
        if self.get_selected_char_count() < 2:
            return None
        return LyricSelection(
            anchor=(self._focus_line_idx, self._focus_char_idx),
            extent=(self._focus_line_range_end, self._focus_char_range_end),
            extended_chars=frozenset(self._ext_selection_chars or ()),
            last_selected=self._last_selected_char,
        )

    def restore_selection(self, selection: LyricSelection) -> None:
        self._reset_ctrl_selection_gesture()
        self._set_legacy_selection_range(*selection.anchor, *selection.extent)
        self._ext_selection_chars = set(selection.extended_chars) or None
        self._last_selected_char = selection.last_selected
        self.update()
        self.selection_changed.emit()

    def get_selected_char_ranges(self) -> list[tuple[int, int, int]]:
        """当前选区的逐行闭区间 ``[(line_idx, start_char, end_char), ...]``。

        - 原始单段选区：按行展开（跨行选区中间行整行选中），与原行为一致；
        - Ctrl 扩展选区：返回所有被选中字符合并后的逐行连续段；
        - 无选区：返回空列表（调用方按既有约定回退当前字符）。
        """
        if not self._project or not self._project.sentences:
            return []
        if self._ext_selection_chars is not None:
            return self._coalesce_chars_to_spans(self._ext_selection_chars)
        sel = self._legacy_normalized_selection()
        if sel is None:
            return []
        return self._range_to_line_spans(*sel)

    def get_selected_char_count(self) -> int:
        """当前选区覆盖的字符对象总数。"""
        return sum(e - s + 1 for _, s, e in self.get_selected_char_ranges())

    def get_selected_text(self) -> str:
        """当前选区覆盖的字符文本（按阅读顺序拼接，不含行分隔）。"""
        if not self._project or not self._project.sentences:
            return ""
        parts: list[str] = []
        for line_idx, start, end in self.get_selected_char_ranges():
            if 0 <= line_idx < len(self._project.sentences):
                chars = self._project.sentences[line_idx].characters
                parts.extend(chars[i].char for i in range(start, end + 1))
        return "".join(parts)

    def selection_contains(self, line_idx: int, char_idx: int) -> bool:
        """指定字符是否在当前选区内。"""
        for li, start, end in self.get_selected_char_ranges():
            if li == line_idx and start <= char_idx <= end:
                return True
        return False

    def clear_extended_selection(self) -> bool:
        """清除 Ctrl 扩展选区；返回是否确实清除了内容。

        不清除 legacy 焦点光标：焦点仍是用户当前的编辑位置，只是不再有
        跨字符选区高亮。
        """
        changed = self._ext_selection_chars is not None
        self._ext_selection_chars = None
        self._last_selected_char = None
        self._reset_ctrl_selection_gesture()
        if changed:
            self.update()
            self.selection_changed.emit()
        return changed

    def collapse_extended_selection_to_last(self) -> Optional[tuple[int, int]]:
        """退出扩展选区，只保留“最后选中”的字符并返回它。

        供 C 类操作（需要退化为普通单字/单行处理的操作）入口调用。
        若最后选中记录失效，则回退到选区中阅读顺序最后的字符。
        """
        if self._ext_selection_chars is None:
            return None
        chars = set(self._ext_selection_chars)
        target = self._last_selected_char
        if target not in chars:
            target = max(chars) if chars else None
        self._ext_selection_chars = None
        self._last_selected_char = None
        self._reset_ctrl_selection_gesture()
        if target is not None and self._project:
            line_idx, char_idx = target
            if 0 <= line_idx < len(self._project.sentences):
                n = len(self._project.sentences[line_idx].characters)
                if n:
                    char_idx = max(0, min(char_idx, n - 1))
                    self._set_legacy_selection_range(
                        line_idx, char_idx, line_idx, char_idx
                    )
                    self.update()
                    self.selection_changed.emit()
                    return (line_idx, char_idx)
        self.update()
        self.selection_changed.emit()
        return None

    def _collapse_extended_then_emit(
        self, signal, target_line: int, target_char: int, *args
    ) -> None:
        """右键菜单 C 类操作：先退出扩展选区，再按最后选中字符/行执行。

        target_* 仅用于非扩展选区的普通菜单路径；扩展选区按需求保留
        “最后选中”的字符，而不是右键命中的字符。
        """
        if self._ext_selection_chars is not None:
            guard = getattr(self, "_c_class_action_guard", None)
            if callable(guard) and not guard():
                return
            last = self.collapse_extended_selection_to_last()
            if last is not None:
                new_args = list(args)
                if new_args:
                    new_args[0] = last[0]
                if len(new_args) >= 2:
                    new_args[1] = last[1]
                signal.emit(*new_args)
                return
        signal.emit(*args)

    def _range_to_line_spans(
        self, start_line: int, start_char: int, end_line: int, end_char: int
    ) -> list[tuple[int, int, int]]:
        """把单段跨行选区展开为逐行连续段（跳过空行，索引夹紧）。"""
        if not self._project or not self._project.sentences:
            return []
        total = len(self._project.sentences)
        start_line = max(0, min(int(start_line), total - 1))
        end_line = max(0, min(int(end_line), total - 1))
        if start_line > end_line:
            start_line, end_line = end_line, start_line
            start_char, end_char = end_char, start_char
        spans: list[tuple[int, int, int]] = []
        for line_idx in range(start_line, end_line + 1):
            chars = self._project.sentences[line_idx].characters
            if not chars:
                continue
            n = len(chars)
            s = int(start_char) if line_idx == start_line else 0
            e = int(end_char) if line_idx == end_line else n - 1
            s = max(0, min(s, n - 1))
            e = max(0, min(e, n - 1))
            if s <= e:
                spans.append((line_idx, s, e))
        return spans

    def _iter_range_chars(self, start_line: int, start_char: int, end_line: int, end_char: int):
        """迭代单段范围覆盖的 (line_idx, char_idx)，逐行连续。"""
        for line_idx, start, end in self._range_to_line_spans(
            start_line, start_char, end_line, end_char
        ):
            for char_idx in range(start, end + 1):
                yield line_idx, char_idx

    def _coalesce_chars_to_spans(
        self, chars: "set[tuple[int, int]]"
    ) -> list[tuple[int, int, int]]:
        """把字符集合合并为逐行连续闭区间列表（已排序）。"""
        by_line: dict[int, list[int]] = {}
        for line_idx, char_idx in chars:
            by_line.setdefault(line_idx, []).append(char_idx)
        spans: list[tuple[int, int, int]] = []
        for line_idx in sorted(by_line):
            if not self._project or line_idx < 0 or line_idx >= len(self._project.sentences):
                continue
            n = len(self._project.sentences[line_idx].characters)
            cols = sorted({c for c in by_line[line_idx] if 0 <= c < n})
            if not cols:
                continue
            start = end = cols[0]
            for col in cols[1:]:
                if col == end + 1:
                    end = col
                else:
                    spans.append((line_idx, start, end))
                    start = end = col
            spans.append((line_idx, start, end))
        return spans

    def _simple_range_from_chars(
        self, chars: "set[tuple[int, int]]"
    ) -> Optional[tuple[int, int, int, int]]:
        """若字符集合恰好等价于原始单段选区，返回其规范区间；否则 None。"""
        spans = self._coalesce_chars_to_spans(chars)
        if not spans or not self._project:
            return None
        if len(spans) == 1:
            line_idx, start, end = spans[0]
            return (line_idx, start, line_idx, end)
        lines = [s[0] for s in spans]
        if len(set(lines)) != len(lines):
            # 同一行内出现多个不连续段 → 不是单段选区
            return None
        first, last = spans[0], spans[-1]
        first_chars = self._project.sentences[first[0]].characters
        last_chars = self._project.sentences[last[0]].characters
        if not first_chars or first[2] != len(first_chars) - 1:
            return None
        if not last_chars or last[1] != 0:
            return None
        by_line = {line_idx: (s, e) for line_idx, s, e in spans}
        for line_idx in range(first[0], last[0] + 1):
            chars_here = self._project.sentences[line_idx].characters
            if not chars_here:
                continue
            if line_idx not in by_line:
                return None
            s, e = by_line[line_idx]
            if line_idx == first[0]:
                if s != first[1] or e != len(chars_here) - 1:
                    return None
            elif line_idx == last[0]:
                if s != 0 or e != last[2]:
                    return None
            elif s != 0 or e != len(chars_here) - 1:
                return None
        return (first[0], first[1], last[0], last[2])

    def _set_legacy_selection_range(
        self, start_line: int, start_char: int, end_line: int, end_char: int
    ) -> None:
        self._focus_line_idx = int(start_line)
        self._focus_char_idx = int(start_char)
        self._focus_line_range_end = int(end_line)
        self._focus_char_range_end = int(end_char)
        self._focus_explicit = True
        self._focus_dragging = False

    def _extended_chars_for_update(self) -> "set[tuple[int, int]]":
        """当前选区（原始或扩展）转成字符集合，供 Ctrl 手势增量修改。"""
        if self._ext_selection_chars is not None:
            return set(self._ext_selection_chars)
        if not self._focus_explicit:
            return set()
        sel = self._legacy_normalized_selection()
        if sel is None:
            return set()
        return set(self._iter_range_chars(*sel))

    def _commit_extended_selection(
        self, chars: "set[tuple[int, int]]", *, notify: bool = True
    ) -> None:
        """提交扩展选区集合；若它恰好构成单段选区，自动退化为原始选区。"""
        self._ext_selection_chars = set(chars) if chars else None
        if self._ext_selection_chars is not None:
            simple = self._simple_range_from_chars(self._ext_selection_chars)
            if simple is not None:
                self._ext_selection_chars = None
                self._set_legacy_selection_range(*simple)
        if self._ext_selection_chars is None:
            self._last_selected_char = None
        if notify:
            self.update()
            self.selection_changed.emit()

    def add_extended_selection_range(
        self,
        start_line: int,
        start_char: int,
        end_line: int,
        end_char: int,
        *,
        active_char: Optional[tuple[int, int]] = None,
    ) -> bool:
        """把一段整字范围追加到 Ctrl 选区；返回选区是否发生变化。"""
        chars = self._extended_chars_for_update()
        new_chars = set(
            self._iter_range_chars(start_line, start_char, end_line, end_char)
        )
        if not new_chars or new_chars <= chars:
            return False
        chars |= new_chars
        self._commit_extended_selection(chars)
        if self._ext_selection_chars is not None:
            target = active_char
            if target not in self._ext_selection_chars:
                target = (end_line, end_char)
            if target in self._ext_selection_chars:
                self._last_selected_char = target
            # 扩展选区没有单一范围；把焦点落在本次追加范围的落点，
            # 让仍按 focus 取目标的旧路径至少指向选区内。
            total = len(self._project.sentences) if self._project else 0
            if total:
                line_idx = max(0, min(int(start_line), total - 1))
                n = len(self._project.sentences[line_idx].characters)
                if n:
                    char_idx = max(0, min(int(start_char), n - 1))
                    self._focus_line_idx = line_idx
                    self._focus_char_idx = char_idx
                    self._focus_line_range_end = line_idx
                    self._focus_char_range_end = char_idx
        return True

    def toggle_extended_selection_char(self, line_idx: int, char_idx: int) -> bool:
        """切换一个字符对象的选中状态（Ctrl+单击）。返回选区是否变化。"""
        if not self._project or line_idx < 0 or line_idx >= len(self._project.sentences):
            return False
        chars_here = self._project.sentences[line_idx].characters
        if char_idx < 0 or char_idx >= len(chars_here):
            return False
        chars = self._extended_chars_for_update()
        key = (line_idx, char_idx)
        if key in chars:
            chars.discard(key)
            if chars:
                keep_line, keep_char = min(chars)
                self._focus_line_idx = keep_line
                self._focus_char_idx = keep_char
                self._focus_line_range_end = keep_line
                self._focus_char_range_end = keep_char
                if self._last_selected_char == key:
                    self._last_selected_char = max(chars)
            else:
                self._focus_line_idx = -1
                self._focus_char_idx = -1
                self._focus_line_range_end = -1
                self._focus_char_range_end = -1
                self._last_selected_char = None
        elif chars:
            chars.add(key)
            self._last_selected_char = key
            self._focus_line_idx = line_idx
            self._focus_char_idx = char_idx
            self._focus_line_range_end = line_idx
            self._focus_char_range_end = char_idx
        else:
            # 尚无选区：先建立单字符选区（原始路径即可）
            self._focus_line_idx = line_idx
            self._focus_char_idx = char_idx
            self._focus_line_range_end = line_idx
            self._focus_char_range_end = char_idx
            self._focus_explicit = True
            self._last_selected_char = key
            self._focus_dragging = False
            self.update()
            self.selection_changed.emit()
            return True
        self._commit_extended_selection(chars)
        return True

    def _ctrl_pending_chars(self) -> "set[tuple[int, int]]":
        if not self._ctrl_sel_active or self._ctrl_sel_anchor is None:
            return set()
        anchor = self._ctrl_sel_anchor
        extent = self._ctrl_sel_extent or anchor
        if anchor[0] > extent[0] or (anchor[0] == extent[0] and anchor[1] > extent[1]):
            anchor, extent = extent, anchor
        return set(self._iter_range_chars(anchor[0], anchor[1], extent[0], extent[1]))

    def _reset_ctrl_selection_gesture(self) -> None:
        self._ctrl_sel_active = False
        self._ctrl_sel_anchor = None
        self._ctrl_sel_extent = None
        self._ctrl_sel_press_pos = None
        self._ctrl_sel_moved = False

    def _char_at_position(self, x: int, y: int) -> Optional[tuple[int, int]]:
        """把控件坐标映射到最近的字符对象（用于 Ctrl 手势，允许落在空白处）。"""
        if not self._project or not self._project.sentences:
            return None
        for rect, line_idx, char_idx in self._char_hitboxes:
            if rect.contains(x, y):
                return line_idx, char_idx
        nearest = self._find_nearest_hitbox(x, y)
        if nearest:
            return nearest[1], nearest[2]
        h = self.height()
        if h <= 0:
            return None
        line_height = self._row_pitch()
        center_y = self._row_origin()
        total = len(self._project.sentences)
        # 仅允许吸附到“当前绘制窗口内”的行：远离歌词区域（如顶部大片空白）
        # 的 Ctrl 单击/拖动不应改选区；空行也不吸附到相邻行，避免误选。
        half_visible = self._visible_lines / 2.0 + 1
        first_visible = max(0, int(self._scroll_center_line - half_visible))
        last_visible = min(total - 1, int(self._scroll_center_line + half_visible))
        raw_line = int(round(self._scroll_center_line + (y - center_y) / line_height))
        if raw_line < first_visible or raw_line > last_visible:
            return None
        by_line: dict[int, list[tuple[QRect, int]]] = {}
        for rect, line_idx, char_idx in self._char_hitboxes:
            by_line.setdefault(line_idx, []).append((rect, char_idx))
        rects = by_line.get(raw_line)
        if not rects:
            return None

        def _hdist(item):
            rect = item[0]
            if x < rect.left():
                return rect.left() - x
            if x > rect.right():
                return x - rect.right()
            return 0

        rect, char_idx = min(rects, key=_hdist)
        return raw_line, char_idx

    def _begin_ctrl_selection(self, x: int, y: int) -> bool:
        hit = self._char_at_position(x, y)
        if hit is None:
            return False
        self._suppress_left_release = False
        self._ctrl_sel_active = True
        self._drag_scroll_timer.stop()
        self._drag_scroll_direction = 0
        self._ctrl_sel_anchor = hit
        self._ctrl_sel_extent = hit
        self._ctrl_sel_press_pos = (x, y)
        self._ctrl_sel_moved = False
        # Ctrl 点击不参与单击/双击链路
        self._pending_click = None
        self._press_pos = None
        self._click_snapshot = None
        self._click_timer.stop()
        self._double_click_handled = False
        self._focus_dragging = False
        return True

    def _finish_ctrl_selection(self, x: int, y: int) -> None:
        anchor = self._ctrl_sel_anchor
        extent = self._ctrl_sel_extent or anchor
        press = self._ctrl_sel_press_pos
        moved = self._ctrl_sel_moved
        if press is not None:
            dx = x - press[0]
            dy = y - press[1]
            if dx * dx + dy * dy > self._CLICK_MOVE_THRESHOLD * self._CLICK_MOVE_THRESHOLD:
                moved = True
        self._reset_ctrl_selection_gesture()
        self._suppress_left_release = False
        self._drag_scroll_timer.stop()
        self._drag_scroll_direction = 0
        if anchor is None:
            return
        if moved and extent is not None and extent != anchor:
            active_char = extent
            if anchor[0] > extent[0] or (
                anchor[0] == extent[0] and anchor[1] > extent[1]
            ):
                anchor, extent = extent, anchor
            self.add_extended_selection_range(
                anchor[0],
                anchor[1],
                extent[0],
                extent[1],
                active_char=active_char,
            )
        else:
            self.toggle_extended_selection_char(anchor[0], anchor[1])
        self.update()

    @property
    def _scroll_target_line(self) -> float:
        """自动居中的目标行。手动滚动时，目标就是当前画面的位置。"""
        return self._scroll_goal if self._scroll_timer.isActive() else self._scroll_center_line

    def _start_scroll(self) -> None:
        if sys.platform == "darwin":
            self._scroll_window = self.window().windowHandle()
        if self._scroll_window is None:
            self._scroll_timer.start(16)
            return

        # macOS 跟随屏幕刷新。窗口 100 ms 没有刷新时才由定时器推进。
        self._scroll_window.installEventFilter(self)
        self._scroll_timer.start(100)
        self._scroll_window.requestUpdate()

    def eventFilter(self, obj, event):
        if obj is self._scroll_window and event.type() == QEvent.Type.UpdateRequest:
            obj.requestUpdate()
            self._scroll_timer.start()
            self._advance_scroll()
        return super().eventFilter(obj, event)

    def _stop_scroll(self) -> None:
        self._scroll_timer.stop()
        if self._scroll_window is not None:
            if not sip.isdeleted(self._scroll_window):
                self._scroll_window.removeEventFilter(self)
            self._scroll_window = None
        self._scroll_velocity = 0.0
        self._scroll_last_tick = None

    def finish_scroll(self) -> bool:
        """立即滚到目标行。返回是否提前结束了动画。"""
        if not self._scroll_timer.isActive():
            return False
        self._stop_scroll()
        self._set_scroll_center(self._scroll_goal)
        return True

    def _take_over_scroll(self) -> None:
        """拖动滚动条或拖选到边缘时，从当前画面接管。"""
        self._stop_scroll()
        self._suspend_auto_scroll()
        self.update()

    def _set_scroll_center(self, center: float) -> None:
        self._scroll_center_line = center
        self._sync_scrollbar_to_scroll_center()
        self.update()

    def _scroll_to_line(
        self, line_idx: float, *, animate: bool = False, snap_if_far: bool = True
    ) -> None:
        """只移动视口。连续换行从当前画面接着滚，重复居中保留原进度。"""
        target = float(line_idx)
        if animate and target == self._scroll_target_line:
            return

        start = self._scroll_center_line
        if (
            not animate
            or start == target
            or (snap_if_far and abs(target - start) * self._row_pitch() > self.height())
            or not can_animate(self)
        ):
            self._stop_scroll()
            self._set_scroll_center(target)
            return

        # 连续换行只改目标，保留上一帧的速度和计时。
        self._scroll_goal = target
        if not self._scroll_timer.isActive():
            self._start_scroll()
        self._mark_horizontal_layout_dirty()
        self.update()

    def _advance_scroll(self) -> None:
        now = time.perf_counter()
        # 首帧走约 1.6% 的距离，常用行高下移动 1～2 像素，排除按键处理耗时。
        if self._scroll_last_tick is None:
            dt = 0.010
        else:
            # 界面卡顿时顺延滚动，避免恢复后一次跳过几帧。
            dt = min(now - self._scroll_last_tick, 1 / 30)
        self._scroll_last_tick = now

        # 临界阻尼的解析解。由静止启动时，约 200 ms 走完九成。
        omega = 19.0
        offset = self._scroll_center_line - self._scroll_goal
        slope = self._scroll_velocity + omega * offset
        decay = math.exp(-omega * dt)
        offset = (offset + slope * dt) * decay
        self._scroll_velocity = (self._scroll_velocity - omega * slope * dt) * decay
        pitch = self._row_pitch()
        center = self._scroll_goal + offset
        if abs(offset) * pitch < 0.5:
            self.finish_scroll()
        elif round(center * pitch) == round(self._scroll_center_line * pitch):
            # 位移与 _row_offset_px 一致。保留动画进度，跳过同一像素上的整屏重绘。
            self._scroll_center_line = center
            self._sync_scrollbar_to_scroll_center()
        else:
            self._set_scroll_center(center)

    def _find_line_for_time(self, time_ms: int) -> Optional[int]:
        """查找当前时间对应的歌词行索引（使用快照索引，O(log n)判断）。

        Args:
            time_ms: 当前播放时间（毫秒）

        Returns:
            行索引，如果没有找到返回 None
        """
        self._ensure_line_switch_points()
        points = self._line_switch_points
        if not points:
            return None

        # Manual seeks can jump backwards or far forwards. The old incremental
        # scan reset to 0 on backwards seeks, making late-song jumps O(n).
        idx = bisect_right(points, (time_ms, sys.maxsize)) - 1
        idx = max(0, min(idx, len(points) - 1))
        self._current_switch_idx = idx
        return points[idx][1]

    @log_slow_method(
        "preview.set_current_time_ms",
        20,
        lambda self, args, kwargs: {
            "time_ms": args[0] if args else kwargs.get("time_ms"),
            "playing": self._is_playing,
            "line": self._current_line_idx,
            "auto_line": self._last_auto_scroll_line_idx,
        },
    )
    def set_current_time_ms(self, time_ms: int) -> None:
        prev_time = self._current_time_ms
        self._current_time_ms = time_ms
        # 自动滚动：检测播放行变化（用于 cooldown 判断），
        # 仅在未挂起时才移动视口（不改变编辑光标 _current_line_idx）
        line_changed = False
        if self._auto_scroll_enabled and self._is_playing:
            target_line_idx = self._find_line_for_time(time_ms)
            if target_line_idx is not None:
                if target_line_idx != self._last_auto_scroll_line_idx:
                    line_changed = True
                    self._last_auto_scroll_line_idx = target_line_idx
                    self._mark_horizontal_layout_dirty()
                    self.auto_scroll_line_changed.emit()
                    if not self._auto_scroll_suspended:
                        self._scroll_to_line(target_line_idx, animate=True)
        # 先确定播放行，避免跳转后还在预热旧位置。
        if self._is_playing:
            self._warm_nearby_cache(budget=2)
        if line_changed:
            # 换行瞬间：视口滚动 + 播放行切换大字体 + 上一行走字收尾，
            # 受影响像素遍布视口，全量重绘
            self.update()
        else:
            self._update_dynamic_playback_rows(prev_time)
        self._last_requested_time_ms = time_ms

    def _line_repaint_rect(self, line_idx: int) -> QRect:
        """单行重绘带：覆盖该行实际绘制内容的完整外沿。

        行内容垂直分布（以行基线 y_center 为基准）：
        - 上方：Ruby（基线 ``y - ascent - ruby_spacing``，墨水再向上一个
          ruby 字高；wipe 裁剪区比墨水再高 2px、连词框再高 1px）。
        - 下方：节奏点 marker（``descent + cp_spacing + marker 字高``）。

        注意不能直接用 ``height / _visible_lines`` 的几何行带：紧凑行距 /
        大字号下几何行带小于内容高度，按它裁剪会把 Ruby 顶端留在重绘区
        外，走字出现"只有下半在动"的横向截断条带。这里按内容包络计算，
        光标行与上下文行字号不同，取两者较大值，光标移动时重绘带不收缩。
        """
        if self.height() <= 0 or self._visible_lines <= 0:
            return self.rect()
        line_height = self._row_pitch()
        y_center = self._row_origin() + self._row_offset_px(line_idx, line_height)
        ascent = max(self._fm_current.ascent(), self._fm_context.ascent())
        descent = max(self._fm_current.descent(), self._fm_context.descent())
        ruby_height = self._fm_ruby.height()
        # IPA 叠加附加符（ĩ̯ 等）与声调字母可能超出字体盒上下沿：加
        # ruby 字体高度的一半作为墨水余量，避免重绘带切掉附加符顶端
        pad = 4 + ruby_height // 2
        top = math.floor(
            y_center - ascent - self._ruby_spacing - ruby_height - pad
        )
        bottom = math.ceil(
            y_center + descent + self._cp_spacing + self._fm_checkpoint.height() + pad
        )
        if self._reference_tracks:
            top = math.floor(y_center - line_height / 2) - pad
            bottom = math.ceil(y_center + line_height / 2) + pad
        return QRect(0, top, self.width(), max(1, bottom - top)).intersected(self.rect())

    def _wipe_affected_lines(
        self, t0: int | None, t1: int, *, visible_only: bool = False,
    ) -> set[int] | None:
        """返回 ``[t0, t1]`` 之间 wipe 状态可能变化的行集合；跨多行返回 None。

        wipe 是 ``_current_time_ms`` 的纯函数，与自动滚动开关、播放状态均
        无关。换行索引覆盖起唱行及其邻行，再按屏幕上各行实际的走字区间
        补齐乱序、同起点及重叠演唱的行。大跨度 seek 回退全量重绘。
        """
        if not self._project or not self._project.sentences:
            return set()
        self._ensure_line_switch_points()
        points = self._line_switch_points
        if t0 is None or t0 == t1:
            lo = hi = t1
        else:
            lo, hi = (t0, t1) if t0 <= t1 else (t1, t0)
        # 包含 lo 所在行和 (lo, hi] 的所有换行点。首个时间点之前仍显示首行。
        start = max(0, bisect_right(points, (lo, sys.maxsize)) - 1)
        stop = max(1, bisect_right(points, (hi, sys.maxsize)))
        if stop - start > 5:
            return None
        rows: set[int] = set()
        if not visible_only:
            # 首帧、排版变化和暂停跳转尚不能只依赖上一帧的几何信息。
            total = len(self._project.sentences)
            for _, li in points[start:stop]:
                rows.update(range(max(0, li - 1), min(total, li + 2)))
        # 最近起唱的行只决定自动跟随。先前起唱的声部可能仍在走字，
        # 且与它相隔多行。只检查上一帧的可见排版，不扫描整曲或整份缓存。
        for idx, row in self._row_geometries.items():
            span = row.layout["wipe_span"]
            if span is not None and span[0] <= hi and lo <= span[1]:
                rows.add(idx)
        if len(rows) > 5:
            return None
        return rows

    def _update_dynamic_playback_rows(self, prev_time: Optional[int] = None) -> None:
        """逐帧只重绘走字状态会变化的行带，其余像素由 backing store 保留。

        行集合必须覆盖所有 wipe 随时间变化的行，而不是仅编辑光标行
        （1.5.1 曾因此回归：从不滚动模式下已打轴行失去光标后走字冻结）：
        - 从不滚动模式：``_last_auto_scroll_line_idx`` 不更新，播放行靠
          ``_wipe_affected_lines`` 按时间区间带出。
        - 暂停 seek：新旧时间所在行的 wipe 显示都会变化。
        - 大跨度 seek：受影响行过多，回退全量重绘。
        """
        stable = bool(
            self._is_playing and prev_time is not None
            and (self._row_geometries or self._reference_geometries)
            and not self._horizontal_layout_dirty
        )
        lo, hi = prev_time, self._current_time_ms
        if prev_time is not None:
            # paintEvent 会再次读取引擎时间。涵盖上次请求和真正绘制的时刻，
            # 避免正放或回跳时漏掉恰好落在排队期间的短音节。
            lo = min(prev_time, self._last_requested_time_ms, self._current_time_ms)
            hi = max(prev_time, self._last_requested_time_ms, self._current_time_ms)
        wipe_rows = self._wipe_affected_lines(lo, hi, visible_only=stable)
        if self._reference_tracks and wipe_rows is not None:
            for idx, spans in self._reference_wipes.items():
                if lo is None or any(a <= hi and lo <= b for a, b in spans):
                    wipe_rows.add(idx)
        if wipe_rows is None:
            self.update()
            return
        if stable:
            # 已排版的稳定视窗有每行实际走字范围（包括借用锚点和连词注音）。
            # 光标/选区/指引变化由各自的 setter 请求重绘，不必每帧连带刷新
            # 静止的邻行。用不连续区域保留相隔多行的重叠声部。
            region = QRegion()
            for idx in wipe_rows:
                region |= QRegion(self._line_repaint_rect(idx))
            if not region.isEmpty():
                self.update(region)
            return

        rows = {self._effective_current_line()}
        # 播放行与编辑光标行可能不同（滚动挂起 / 从不滚动），二者都要刷新；
        # 自动滚动激活时 effective_current 已是播放行，此处为幂等兜底。
        if (
            self._is_playing
            and self._auto_scroll_enabled
            and self._last_auto_scroll_line_idx >= 0
        ):
            rows.add(self._last_auto_scroll_line_idx)
        if self._preview_guide_enabled:
            rows.add(self._current_line_idx)
        rows.update(wipe_rows)
        dirty = QRect()
        for line_idx in rows:
            dirty = dirty.united(self._line_repaint_rect(line_idx))
        if dirty.isValid() and not dirty.isEmpty():
            self.update(dirty)
        else:
            self.update()

    def _start_prewarm(self) -> None:
        """打开/换项目：同步预热 current_line 附近一屏（原就近预热口径）。

        预热拆为两路，不再做全曲扫描（旧全量预渲染 10k 字符实测 ≈67ms 卡 UI）：
          1. current_line 就近：本方法（打开时一次）+ 播放/导航期间的
             _warm_nearby_cache 增补（既有调用点不变）；
          2. 可视窗口：_on_viewport_settled（滚动停稳后防抖触发）。
        两路渲染前都会经 _get_sentence_render_data 的行版本校验——版本未变
        直接复用缓存条目，做过即跳过。非首尾行的渲染数据受前后第一个有
        时间戳行的影响（wipe 锚点跨行借用），该依赖由
        _invalidate_line_and_dependents 在编辑时把受影响行版本 +1 表达，
        预热据此自动重渲，不会互相覆盖。
        """
        self._warm_nearby_cache(budget=max(getattr(self, "_visible_lines", 8) + 2, 8))

    def _on_viewport_settled(self) -> None:
        """视口稳定后：重算横向滚动条范围并预热可视窗口内的行。"""
        if not self._preview_rows():
            return
        # 可视窗口测量（内部对已缓存行零成本复用）
        self._update_horizontal_scrollbar_range()
        if not self.isVisible():
            return
        for idx in self._target_rows(len(self._project.sentences)):
            sentence = self._project.sentences[idx]
            if not sentence.characters:
                continue
            self._prewarm_sentence_states(idx, sentence)

    def showEvent(self, a0):
        super().showEvent(a0)
        # 重新可见：立即处理当前视口（不等防抖）
        self._on_viewport_settled()

    @log_slow_method(
        "preview.warm_nearby_cache",
        12,
        lambda self, args, kwargs: {
            "budget": args[0] if args else kwargs.get("budget", 2),
            "line": self._current_line_idx,
            "auto_line": self._last_auto_scroll_line_idx,
            "cache": len(self._sentence_cache),
        },
    )
    def _warm_nearby_cache(self, budget: int = 2) -> None:
        """按 L, L+1, L-1, L+2, L-2, ... 的就近扩散顺序预热 _sentence_cache。

        - 每次最多预热 budget 句，避免阻塞 paint
        - 每行同时预热 ``cur`` / ``ctx`` 两种排版状态
        - 两种状态均已缓存且版本匹配的行直接跳过，不重复计算
        - 行号边界：center 被 clamp 到 [0, n-1]，扩散候选再次越界检查；
          两端都越界后早退，避免无意义空转
        """
        if not self._project or not self._project.sentences:
            return
        sentences = self._project.sentences
        n = len(sentences)
        if n <= 0:
            return
        # 播放+自动滚动时以播放行为中心预热，否则以编辑光标为中心
        if (
            self._is_playing
            and self._auto_scroll_enabled
            and not self._auto_scroll_suspended
            and self._last_auto_scroll_line_idx >= 0
        ):
            center = max(0, min(self._last_auto_scroll_line_idx, n - 1))
        else:
            center = max(0, min(self._current_line_idx, n - 1))
        warmed = 0
        max_radius = max(4, budget * 2, self._visible_lines)
        max_radius = min(max_radius, n - 1)
        for offset in range(max_radius + 1):
            # 扩散序：0, +1, -1, +2, -2, +3, -3, ...
            if offset == 0:
                candidates = (center,)
            else:
                candidates = (center + offset, center - offset)
            any_valid = False
            for idx in candidates:
                if idx < 0 or idx >= n:
                    continue
                any_valid = True
                sentence = sentences[idx]
                if not sentence.characters:
                    continue
                if not self._prewarm_sentence_states(idx, sentence):
                    continue
                warmed += 1
                if warmed >= budget:
                    return
            # 两端都越界（向前到 0、向后到 n-1 之外）→ 无需继续扩散
            if offset > 0 and not any_valid:
                return

    def _prewarm_sentence_states(self, idx: int, sentence) -> bool:
        """补齐一行的当前行/上下文行排版缓存，返回是否实际计算过。"""
        rendered = False
        for font_key, fm in (("cur", self._fm_current), ("ctx", self._fm_context)):
            cache_key = (idx, font_key)
            entry = self._sentence_cache.get(cache_key)
            line_version = self._line_versions.get(idx, 0)
            if (
                entry
                and entry["v"] == line_version
                and entry["gv"] == self._global_version
            ):
                continue
            self._get_sentence_render_data(idx, sentence, fm, font_key)
            rendered = True
        return rendered

    def set_global_offset(self, offset_ms: int):
        """设置全局偏移量（毫秒），更新所有字符的时间戳"""
        self._global_offset_ms = offset_ms
        self._invalidate_switch_points()
        # 偏移变更时，清除缓存使 wipe 区间重新计算
        self._sentence_cache.clear()
        self._mark_horizontal_layout_dirty()
        self.update()

    def set_audio_engine(self, engine):
        """设置音频引擎引用，使 paintEvent 可主动拉取高精度时间。"""
        self._audio_engine = engine
        self._line_versions.clear()
        self._global_version += 1
        self.update()

    def set_alignment(self, alignment: str):
        """设置歌词对齐方式。

        Args:
            alignment: "left"（左对齐）、"center"（居中对齐）或 "right"（右对齐）
        """
        if alignment not in ("left", "center", "right"):
            alignment = "center"
        if self._alignment != alignment:
            self._alignment = alignment
            self._mark_horizontal_layout_dirty()
            self.update()

    def set_alignment_margin(self, margin: int):
        """设置左/右对齐时的页边距。

        Args:
            margin: 页边距像素值
        """
        margin = max(0, min(500, margin))
        if self._alignment_margin != margin:
            self._alignment_margin = margin
            self._mark_horizontal_layout_dirty()
            self.update()

    def set_singer_labels(self, enabled: bool, width: int) -> None:
        enabled = bool(enabled)
        width = singer_label_width(width)
        if (enabled, width) == (self._show_singer_labels, self._singer_label_width):
            return
        self._show_singer_labels = enabled
        self._singer_label_width = width
        self._singer_labels_visible = self.singer_labels_visible_for(
            getattr(self._project, "active_track", None)
        )
        self._singer_label_hits.clear()
        self._mark_horizontal_layout_dirty()
        self.update()

    def singer_labels_visible_for(self, track) -> bool:
        """返回一条轴实际是否显示标签；未单独选择过的轴跟随软件设置。"""
        override = getattr(track, "show_singer_labels", None)
        return self._show_singer_labels if override is None else bool(override)

    def refresh_singer_labels(self) -> None:
        """刷新当前轴的显示状态和行内归属，不重排文字和时间轴。"""
        visible = self.singer_labels_visible_for(
            getattr(self._project, "active_track", None)
        )
        if visible != self._singer_labels_visible:
            self._singer_labels_visible = visible
            self._mark_horizontal_layout_dirty()
        self._singer_label_hits.clear()
        for layout in self._sentence_cache.values():
            layout.pop("label_singers", None)
        self.update()

    def set_font_sizes(self, base_size: int, current_line_size: int = 0, ruby_size: int = 10, cp_size: int = 8, line_height_factor: float = 1.20, ruby_spacing: int = 4, main_font: str = DEFAULT_FONT_FAMILY, ruby_font: str = DEFAULT_FONT_FAMILY, cp_spacing: int = 4):
        """设置字体大小/字体族并自动适配预览行数。

        Args:
            base_size: 基础字体大小（非当前行）
            current_line_size: 当前行放大字体大小，0 表示自动比基础大4
            ruby_size: 注音字体大小
            cp_size: 节奏点标记字体大小
            line_height_factor: 行高系数（默认1.20）
            ruby_spacing: Ruby与主文字的垂直间距（默认4px）
            main_font: 主文字（当前行/上下文行）字体族，缺失时回退微软雅黑
            ruby_font: Ruby 注音字体族，缺失时回退微软雅黑。
                节奏点标记字体固定为微软雅黑，不随设置变化。
            cp_spacing: 节奏点标记顶端与主文字底部（descent）之间的垂直间距（默认4px）。
                Marker 顶端按此 gap 对齐，避免大 cp_size 时被主文字遮盖上半。
        """
        from strange_uta_game.frontend.font_utils import lyrics_font

        context_size = max(1, min(99, base_size))
        current_size = max(1, min(99, current_line_size if current_line_size > 0 else base_size + 4))
        ruby_size = max(1, min(99, ruby_size))
        cp_size = max(1, min(99, cp_size))
        line_height_factor = max(-1.0, min(5.0, line_height_factor))
        ruby_spacing = max(0, min(99, ruby_spacing))
        cp_spacing = max(0, min(99, cp_spacing))

        fonts = (
            lyrics_font(main_font, current_size, QFont.Weight.Bold),
            lyrics_font(main_font, context_size),
            with_ruby_stress_fallback(lyrics_font(ruby_font, ruby_size)),
            self._build_checkpoint_font(cp_size),
        )
        if (
            fonts == (self._font_current, self._font_context, self._font_ruby, self._font_checkpoint)
            and self._ruby_spacing == ruby_spacing
            and self._cp_spacing == cp_spacing
            and self._line_height_factor == line_height_factor
        ):
            return
        self._font_current, self._font_context, self._font_ruby, self._font_checkpoint = fonts
        self._fm_current = QFontMetrics(self._font_current)
        self._fm_context = QFontMetrics(self._font_context)
        self._fm_ruby = QFontMetrics(self._font_ruby)
        self._fm_checkpoint = QFontMetrics(self._font_checkpoint)
        self._reset_text_metrics()
        self._ruby_spacing = ruby_spacing
        self._cp_spacing = cp_spacing
        self._line_height_factor = line_height_factor

        self._recompute_visible_lines()

        # 字体/marker 字符变化后刷新 marker 字形顶端缓存
        self._recompute_marker_glyph_top()

        # 清除缓存并重绘
        self._sentence_cache.clear()
        self._line_versions.clear()
        self._global_version += 1
        self._update_scrollbar_range()
        self._mark_horizontal_layout_dirty()
        self._update_horizontal_scrollbar_range()
        self.update()

    def _preview_rows(self) -> int:
        if not self._project:
            return 0
        count = len(self._project.sentences)
        for track in self._reference_tracks:
            count = max(count, len(track.sentences))
        return count

    def _reference_height(self) -> int:
        return self._fm_reference.height() + (
            self._fm_ruby.height() + 2 if self._reference_ruby else 0
        )

    def _editing_height(self) -> int:
        # 多轴的行组共用一个中心距，用户也可以把上下文设得比当前行大。
        text_height = self._fm_current.height()
        if self._reference_tracks:
            text_height = max(text_height, self._fm_context.height())
        return (
            text_height
            + self._fm_ruby.height()
            + self._ruby_spacing
            + self._cp_spacing
            + self._fm_checkpoint.height()
        )

    def _line_height_px(self) -> float:
        """单行像素高度：当前行字体 + ruby + 节奏点标记 + 间距，乘行高系数。"""
        # factor<=0 时视为极紧凑（显示最多行），避免除以零
        safe_factor = max(0.05, self._line_height_factor)
        if self._reference_tracks:
            # 同行按字形紧排，行距系数只作用于相邻两组的中心距。
            height = self._stack_height()
            return max(height + 4, height * safe_factor)
        return self._editing_height() * safe_factor

    def _row_pitch(self) -> float:
        if self._reference_tracks:
            return self._line_height_px()
        return self.height() / max(1, self._visible_lines)

    def _stack_height(self) -> int:
        return self._editing_height() + len(self._reference_tracks) * self._reference_height()

    def _references_before_edit(self) -> int:
        before = 0
        for track in self._project.tracks:
            if track.id == self._project.active_track_id:
                break
            before += int(track.visible)
        return before

    def _editing_offset(self) -> float:
        """编辑轴中心相对整组歌词中心的位置，与标签顺序一致。"""
        if not self._reference_tracks:
            return 0.0
        return (self._references_before_edit() - len(self._reference_tracks) / 2) * self._reference_height()

    def _row_offset_px(self, index: int, pitch: float) -> int:
        # 每行的位置和视口位移分别取整，每帧所有行平移相同的像素数。
        return round(index * pitch) - round(self._scroll_center_line * pitch)

    def editing_row_center(self, index: int) -> int:
        origin = round(self._row_origin() + self._editing_offset())
        return origin + self._row_offset_px(index, self._row_pitch())

    def empty_edit_height(self) -> int:
        return max(26, self._fm_current.height() + 6)

    def _row_origin(self) -> float:
        """居中一组歌词。整组放不下时，优先保证编辑轴在浮层下方可见。"""
        center = self.height() / 2.0
        if not self._reference_tracks:
            return center
        height = self._stack_height()
        first = center - height / 2
        if first >= self._overlay_bottom:
            return center
        # 靠近窗口边缘时只移动必要的距离，保留尽量多的上下文。
        active_top = center + self._editing_offset() - self._editing_height() / 2
        bottom_limit = self.height() - self._editing_height() - 4
        top_limit = max(0, min(bottom_limit, self._overlay_bottom))
        return center + max(top_limit, min(active_top, bottom_limit)) - active_top

    def _scroll_limits(self) -> tuple[float, float]:
        """允许超高歌词组的首尾参考轴滚入视口，即使工程只有一行。"""
        total = self._preview_rows()
        last = float(max(0, total - 1))
        if not total or not self._reference_tracks:
            return 0.0, last
        center = self._row_origin()
        half = self._stack_height() / 2
        pitch = self._row_pitch()
        return (min(0.0, (center - half - self._overlay_bottom) / pitch),
                last + max(0.0, (center + half + 4 - self.height()) / pitch))

    def _scroll_step(self) -> float:
        if self._reference_tracks and self._stack_height() + self._overlay_bottom > self.height():
            return max(1, self.height() - self._overlay_bottom) * .7 / self._row_pitch()
        return 1.0

    def _recompute_visible_lines(self) -> None:
        """按当前高度重算可见行数（行高不变，行数跟随视口）。"""
        line_h = self._line_height_px()
        h = self.height() if self.height() > 0 else 600
        if self._reference_tracks:
            self._visible_lines = max(1, min(15, round(h / line_h)))
        else:
            self._visible_lines = max(self._min_visible_lines, min(15, int(h / line_h)))
        self._update_scrollbar_range()
        self._mark_horizontal_layout_dirty()
        self._update_horizontal_scrollbar_range()
        self.update()

    def set_min_visible_lines(self, minimum: int) -> None:
        """可见行数下限（1~3）：双谱模式放宽到 1 行，其余模式保持 3 行。

        下限变化立即重算行数并刷新滚动条——高度协商（EditorInterface 的
        预览让位）与行数计算共用这一入口。
        """
        minimum = max(1, min(3, int(minimum)))
        if minimum == self._min_visible_lines:
            return
        self._min_visible_lines = minimum
        self._recompute_visible_lines()

    def single_line_height(self) -> int:
        """单行显示所需的像素高度（双谱模式预览压缩到 1 句时的让位下限）。"""
        return max(1, int(math.ceil(self._line_height_px())))

    def set_checkpoint_markers(self, markers: dict[str, str]):
        """设置 checkpoint 标记字符并刷新缓存。"""
        if all(self._checkpoint_markers.get(k) == v for k, v in markers.items()):
            return
        self._checkpoint_markers.update(markers)
        self._recompute_marker_glyph_top()
        self._sentence_cache.clear()
        self._line_versions.clear()
        self._global_version += 1
        self._mark_horizontal_layout_dirty()
        self.update()

    def set_needs_guide_style(self, symbol: str, size: int) -> None:
        """设置导唱待办标记符号与字号。"""
        symbol = (symbol or "✚").strip() or "✚"
        size = max(4, min(64, int(size)))
        if symbol == self._needs_guide_symbol and size == self._needs_guide_size:
            return
        self._needs_guide_symbol = symbol
        self._needs_guide_size = size
        self._font_needs_guide = ui_font(size, QFont.Weight.Bold)
        self._fm_needs_guide = QFontMetrics(self._font_needs_guide)
        self.update()

    def request_repaint(self):
        """Request a repaint without invalidating sentence layout caches."""
        self.update()

    def _refresh_ruby_timing_state(self, line_idx: int) -> None:
        """只刷新 Ruby 静态打轴状态，保留既有走字时间轴缓存。"""
        if (
            not self._project
            or line_idx < 0
            or line_idx >= len(self._project.sentences)
        ):
            return

        # 退格可能删除该行最早的时间戳。保留走字锚点，同时更新播放换行索引。
        self._invalidate_switch_line(line_idx)
        self._next_anchors.clear()
        self._prev_anchors.clear()
        self._row_geometries.pop(line_idx, None)
        characters = self._project.sentences[line_idx].characters
        fm_ruby = self._fm_ruby
        for font_key in ("cur", "ctx"):
            entry = self._sentence_cache.get((line_idx, font_key))
            if entry is None:
                continue
            char_spans, group_spans = _ruby_timed_span_maps(
                fm_ruby,
                characters,
                entry["linked_leader_groups"],
                entry["linked_non_leader"],
            )
            entry["char_ruby_timed_spans"] = char_spans
            entry["group_ruby_timed_spans"] = group_spans

        self.update()

    def _update_display(self):
        self._global_version += 1
        self._invalidate_switch_points()
        # 内容（句子数）可能在结构性编辑后变化（如首次粘贴/导入歌词使项目从空
        # 变为有句子），需同步刷新滚动条的可见性与 range；否则滚动条会一直停留在
        # 初始的隐藏状态，直到某次 resize/主题切换才被动显示。
        self._update_scrollbar_range()
        self._mark_horizontal_layout_dirty()
        self.update()

    def _invalidate_line(self, line_idx: int):
        """使特定行的缓存失效（用于行内数据改变时）"""
        self._next_anchors.pop(line_idx, None)
        self._prev_anchors.pop(line_idx, None)
        self._line_versions[line_idx] = self._line_versions.get(line_idx, 0) + 1
        self._mark_horizontal_layout_dirty()
        self.update()

    @staticmethod
    def _line_anchor(line, *, forward: bool) -> tuple[bool, int | None]:
        """返回是否停止跨行查找和可借时间。未完成打轴的行阻断查找。"""
        anchor = None
        for ch in line.characters:
            if ch.is_sentence_end and ch.global_sentence_end_ts is None:
                return True, None
            if ch.check_count > 0 and not ch.global_timestamps:
                return True, None
            if forward:
                # 往后找首个普通时间戳，仍须检查后面是否有未完成的节奏点。
                if ch.global_timestamps and anchor is None:
                    anchor = int(ch.global_timestamps[0])
            else:
                # 往前找末尾时间，包含停顿点。
                if ch.global_timestamps:
                    ts = int(ch.global_timestamps[-1])
                    anchor = ts if anchor is None else max(anchor, ts)
                if ch.is_sentence_end:
                    ts = int(ch.global_sentence_end_ts)
                    anchor = ts if anchor is None else max(anchor, ts)
        return anchor is not None, anchor

    def _invalidate_line_and_dependents(self, changed_idx: int) -> None:
        """失效该行及其缓存依赖闭包内的所有行。

        per-line cache 不是纯行内的：每行的 wipe 计算会调
        `_adjacent_anchor` 寻找前后行时间戳，
        两者会跨过「全 cc=0 且无时间戳」的空行，直到找到能产出时间戳的行或屏障行。
        因此 line C 的改动可影响半径任意大的相邻行 —— 只要中间隔的全是可跳过的空行。
        这里按真实扫描语义双向扩散失效，确保 A·B(空)·C·D(空)·E 这种排布下 A/E 也被刷新。
        """
        if not self._project or not self._project.sentences:
            return
        sentences = self._project.sentences
        total = len(sentences)
        if not (0 <= changed_idx < total):
            return

        # 行内容变化可能改变行起始时间戳 → 换行快照置脏，
        # 待 _wipe_affected_lines / set_playing 下次使用前重建
        self._invalidate_switch_line(changed_idx)
        self._invalidate_line(changed_idx)

        # 向前：L < C 的行，其 forward-scan 能否到达 C，
        # 取决于 [L+1..C-1] 是否全为「next-scan 不阻断」。
        idx = changed_idx - 1
        while idx >= 0:
            self._invalidate_line(idx)
            if self._line_anchor(sentences[idx], forward=True)[0]:
                break
            idx -= 1

        # 向后：L > C 的行，其 prev-scan 能否到达 C，
        # 取决于 [C+1..L-1] 是否全为「prev-scan 不阻断」。
        idx = changed_idx + 1
        while idx < total:
            self._invalidate_line(idx)
            if self._line_anchor(sentences[idx], forward=False)[0]:
                break
            idx += 1

    # ---- 窗口大小变化 ----

    def resizeEvent(self, event):
        """窗口大小变化时重新计算可见行数，保持行高不变。"""
        super().resizeEvent(event)
        if hasattr(self, '_fm_current') and hasattr(self, '_fm_ruby'):
            self._recompute_visible_lines()
        self._update_scrollbar_geometry()

    # ---- 滚动 ----

    def wheelEvent(self, a0):
        """双指按主轴浏览歌词，鼠标用 Alt+滚轮横向浏览长行。"""
        if not a0 or not self._preview_rows():
            return
        alt = a0.modifiers() & Qt.KeyboardModifier.AltModifier
        if is_trackpad_scroll(a0):
            dx, dy = self._trackpad.pixels(a0)
            if dx or alt:
                bar = self._horizontal_scrollbar
                delta = round(dx or dy)
                if bar.isVisible() and delta:
                    self._suspend_auto_scroll()
                    bar.setValue(bar.value() - delta)
            elif dy:
                self.autoscroll_scroll_by(-dy)
            a0.accept()
            return
        if alt:
            if self._horizontal_scrollbar.isVisible():
                angle = a0.angleDelta()
                delta = angle.y() or angle.x()
                if delta:
                    steps = delta / 120.0
                    value = self._horizontal_scrollbar.value()
                    step = self._horizontal_scrollbar.singleStep()
                    self._horizontal_scrollbar.setValue(
                        int(round(value - steps * step))
                    )
                    a0.accept()
            return
        self._suspend_auto_scroll()
        delta = a0.angleDelta().y()
        # 静止时不足一格的位移直接跟手。连拨时小位移也累加到目标，避免中途跳完。
        first, last = self._scroll_limits()
        target = self._scroll_target_line - delta / 120.0 * self._scroll_step()
        self._scroll_to_line(
            max(first, min(last, target)),
            animate=abs(delta) >= 120 or self._scroll_timer.isActive(),
            snap_if_far=False,
        )

    def autoscroll_can_scroll(self) -> bool:
        """中键自动滚动协议（见 frontend/middle_autoscroll.py）：有多行可浏览。"""
        first, last = self._scroll_limits()
        return last > first

    def autoscroll_scroll_by(self, pixels: float) -> None:
        """中键自动滚动和触控板按像素纵向浏览歌词，挂起自动跟随。"""
        if not self.autoscroll_can_scroll() or self.height() <= 0:
            return
        line_height = self._row_pitch()
        first, last = self._scroll_limits()
        new_center = max(first, min(last, self._scroll_center_line + pixels / line_height))
        if new_center == self._scroll_center_line == self._scroll_target_line:
            return
        self._suspend_auto_scroll()
        self._scroll_to_line(new_center)

    def _on_horizontal_scrollbar_changed(self, _value: int):
        self.update()

    def _mark_horizontal_layout_dirty(self) -> None:
        self._horizontal_layout_dirty = True

    def _effective_current_line(self) -> int:
        if (
            self._is_playing
            and self._auto_scroll_enabled
            and not self._auto_scroll_suspended
            and self._last_auto_scroll_line_idx >= 0
        ):
            return self._last_auto_scroll_line_idx
        return self._current_line_idx

    @property
    def _text_origin(self) -> int:
        """不显示标签时的正文起点，保留行号后的 5 px 间距。"""
        return self._line_number_margin + 5

    def _text_area_bounds(self) -> tuple[int, int]:
        """编辑轴、参考轴和横向滚动条共用同一正文区域。"""
        left = self._text_origin
        right = self.width() - (self._SCROLLBAR_WIDTH if self._scrollbar.isVisible() else 0)
        if self._singer_labels_visible:
            left += min(self._singer_label_width, max(0, right - left - self._MIN_LYRIC_WIDTH))
        return left, right

    def _line_start_x(self, total_text_width: int, left: int, right: int) -> int:
        available_width = right - left
        if self._alignment == "center":
            return left + (available_width - total_text_width) // 2
        margin = self._alignment_margin
        if self._alignment == "left":
            # 左对齐时标签优先放进已有页边距，不重复挤占正文空间。
            margin = max(0, margin - (left - self._text_origin))
        if self._singer_labels_visible:
            margin = min(margin, max(0, available_width - self._MIN_LYRIC_WIDTH))
        if self._alignment == "left":
            return left + margin
        return right - total_text_width - margin

    def _horizontal_shift(self) -> int:
        if not self._horizontal_scrollbar.isVisible():
            return 0
        return self._horizontal_max_shift - self._horizontal_scrollbar.value()

    def _update_scrollbar_geometry(self) -> None:
        scroll_w = getattr(self, "_SCROLLBAR_WIDTH", 14)
        horizontal_h = (
            self._HORIZONTAL_SCROLLBAR_HEIGHT
            if self._horizontal_scrollbar.isVisible()
            else 0
        )
        self._scrollbar.setGeometry(
            self.width() - scroll_w, 0, scroll_w, self.height() - horizontal_h
        )
        self._horizontal_scrollbar.setGeometry(
            0,
            self.height() - self._HORIZONTAL_SCROLLBAR_HEIGHT,
            self.width() - (scroll_w if self._scrollbar.isVisible() else 0),
            self._HORIZONTAL_SCROLLBAR_HEIGHT,
        )

    def _target_rows(self, count: int) -> range:
        """横向滚动范围和预热按目标行所在的一屏计算，跳过中途经过的行。"""
        center = self._scroll_target_line
        half = self._visible_lines / 2 + 1
        first = max(0, int(center - half))
        last = min(count - 1, int(center + half) + 1)
        return range(first, last + 1)

    def _update_horizontal_scrollbar_range(self) -> None:
        """目标视口中有超宽行时显示横向滚动条。"""
        self._horizontal_layout_dirty = False
        self._viewport_calc_center = self._scroll_target_line
        bar = self._horizontal_scrollbar
        old_shift = self._horizontal_shift()

        if not self._preview_rows():
            bar.blockSignals(True)
            bar.setRange(0, 0)
            bar.setValue(0)
            bar.setVisible(False)
            bar.blockSignals(False)
            self._horizontal_max_shift = 0
            self._update_scrollbar_geometry()
            return

        left, right = self._text_area_bounds()
        if right <= left:
            return

        min_x = left
        max_right = right
        effective_current = self._effective_current_line()
        for idx in self._target_rows(self._preview_rows()):
            for track in self._reference_tracks:
                if idx < len(track.sentences):
                    layout = self._reference_layout(track, idx)
                    width = int(layout["total_text_width"])
                    x = self._line_start_x(width, left, right)
                    min_x, max_right = min(min_x, x), max(max_right, x + width)
            if idx >= len(self._project.sentences):
                continue
            sentence = self._project.sentences[idx]
            is_current = idx == effective_current
            fm = self._fm_current if is_current else self._fm_context
            render_data = self._get_sentence_render_data(
                idx, sentence, fm, "cur" if is_current else "ctx"
            )
            width = int(render_data["total_text_width"])
            start_x = self._line_start_x(width, left, right)
            min_x = min(min_x, start_x)
            max_right = max(max_right, start_x + width)

        min_shift = min(0, right - max_right)
        max_shift = max(0, left - min_x)
        span = max_shift - min_shift
        self._horizontal_max_shift = max_shift

        bar.blockSignals(True)
        if span <= 0:
            bar.setRange(0, 0)
            bar.setValue(0)
            bar.setVisible(False)
            self._horizontal_max_shift = 0
        else:
            bar.setRange(0, span)
            bar.setPageStep(max(1, right - left))
            bar.setValue(max(0, min(span, max_shift - old_shift)))
            bar.setVisible(True)
        bar.blockSignals(False)
        self._update_scrollbar_geometry()

    def _on_scrollbar_changed(self, value: int):
        """滚动条拖动 → 更新视口中央行索引"""
        if not self._preview_rows():
            return
        self._suspend_auto_scroll()
        self._scroll_to_line(value / self._SCROLL_SCALE)

    def _update_scrollbar_range(self):
        """根据当前句子总数刷新滚动条的 range / pageStep。

        滑块长度遵循"可见行数 / 总行数"的比例（与一般网页滚动条一致）：
        - 全部可见、不可滚动时 range 收为 0，滑块填满整条；
        - 可滚动时令 pageStep/(range跨度+pageStep)=visible/total，内容越长滑块越短，
          下限由全局 QSS 的 min-height 兜底。
        """
        self._scrollbar.blockSignals(True)
        total = self._preview_rows()
        if not total:
            self._scrollbar.setVisible(False)
            self._scrollbar.blockSignals(False)
            return
        visible = max(1, self._visible_lines)
        self._scrollbar.setVisible(True)
        first, last = self._scroll_limits()
        if first < 0 or last > total - 1:
            scale = self._SCROLL_SCALE
            self._scrollbar.setRange(round(first * scale), round(last * scale))
            self._scrollbar.setSingleStep(max(1, round(self._scroll_step() * scale)))
            self._scrollbar.setPageStep(max(1, round(self.height() / self._row_pitch() * scale)))
        elif total <= visible:
            # 全部可见、不可滚动：滑块填满整条
            self._scrollbar.setRange(0, 0)
            self._scrollbar.setPageStep(self._SCROLL_SCALE)
            self._scrollbar.setValue(0)
        else:
            # value 仍以"中心行"为单位映射到 [0, (total-1)*SCALE]，与
            # _sync_scrollbar_to_scroll_center / _on_scrollbar_changed 保持一致；
            # pageStep 取使滑块占比恰为 visible/total 的值。
            max_val = (total - 1) * self._SCROLL_SCALE
            page = int(round(visible * max_val / (total - visible)))
            self._scrollbar.setRange(0, max_val)
            self._scrollbar.setPageStep(page)
            self._scrollbar.setSingleStep(self._SCROLL_SCALE)  # 点击箭头 = 1 行
        self._scrollbar.blockSignals(False)

    def _sync_scrollbar_to_scroll_center(self):
        """将 _scroll_center_line 同步到滚动条 value（阻断信号防循环）"""
        if not self._preview_rows():
            return
        val = int(round(self._scroll_center_line * self._SCROLL_SCALE))
        val = max(self._scrollbar.minimum(), min(self._scrollbar.maximum(), val))
        self._scrollbar.blockSignals(True)
        self._scrollbar.setValue(val)
        self._scrollbar.blockSignals(False)

    # ---- 点击 ----

    def event(self, event):
        if event.type() == QEvent.Type.ToolTip:
            for rect, singers in self._singer_label_hits:
                if rect.contains(event.pos()):
                    names = "\n".join(s.name for s in singers)
                    QToolTip.showText(event.globalPos(), names, self, rect)
                    return True
        return super().event(event)

    def _in_singer_label_column(self, x: float) -> bool:
        return self._singer_labels_visible and self._line_number_margin <= x < self._text_area_bounds()[0]

    def focusOutEvent(self, a0=None):
        """失焦时取消未完成的 Ctrl 手势（弹出菜单/切换窗口会抢走鼠标释放）。"""
        if self._ctrl_sel_active:
            self._reset_ctrl_selection_gesture()
            self._drag_scroll_timer.stop()
            self._drag_scroll_direction = 0
            self.update()
        super().focusOutEvent(a0)

    def hideEvent(self, a0=None):
        """隐藏时结束滚动，取消未完成的 Ctrl 手势。"""
        self.finish_scroll()
        if self._ctrl_sel_active:
            self._reset_ctrl_selection_gesture()
            self._drag_scroll_timer.stop()
            self._drag_scroll_direction = 0
        super().hideEvent(a0)

    def mousePressEvent(self, a0: Optional[QMouseEvent]):
        if a0 and self._in_singer_label_column(a0.position().x()):
            # 横向滚动后，标签下方可能有被裁掉的字符和节奏点。
            self._suppress_left_release = a0.button() == Qt.MouseButton.LeftButton
            a0.accept()
            return
        if a0 and a0.button() == Qt.MouseButton.LeftButton:
            for rect, tid, row, char in self._reference_hits:
                if rect.contains(a0.position().toPoint()):
                    self._click_timer.stop()
                    self.track_char_clicked.emit(tid, row, char)
                    self._suppress_left_release = True
                    a0.accept()
                    return
        if not a0 or not self._project or not self._project.sentences:
            return
        if a0.button() == Qt.MouseButton.MiddleButton:
            return  # 中键归应用级自动滚动，不再当作左键点选
        self._suspend_auto_scroll()

        click_x = int(a0.position().x())
        click_y = int(a0.position().y())

        # 右键点击 → 打开上下文菜单
        if a0.button() == Qt.MouseButton.RightButton:
            # 右键会抢走左键释放：先取消未完成的 Ctrl 手势，避免下次左键被误提交
            self._suppress_left_release = False
            if self._ctrl_sel_active:
                self._reset_ctrl_selection_gesture()
                self._drag_scroll_timer.stop()
                self._drag_scroll_direction = 0
                self.update()
            self._show_context_menu(a0.globalPosition().toPoint(), click_x, click_y)
            return

        # Ctrl+左键：跨字符多选（点击切换单字 / 拖拽追加一段）。
        # 不移动打轴光标、不参与单击/双击链路；空白处按下不改变已有选区。
        if a0.modifiers() & Qt.KeyboardModifier.ControlModifier:
            if self._begin_ctrl_selection(click_x, click_y):
                self.update()
            else:
                # 空白处 Ctrl+左键：不改变已有选区，也不触发普通单击
                self._suppress_left_release = True
            return

        # 取消可能残留的 Ctrl 手势（例如上一下左键释放被弹出菜单抢走）。
        self._suppress_left_release = False
        if self._ctrl_sel_active:
            self._reset_ctrl_selection_gesture()
            self._drag_scroll_timer.stop()
            self._drag_scroll_direction = 0
        self._shift_dragging = bool(a0.modifiers() & Qt.KeyboardModifier.ShiftModifier)
        if self._shift_dragging:
            hit = self._char_at_position(click_x, click_y)
            if hit is None:
                self._suppress_left_release = True
                return
            self._pending_click = None
            self._press_pos = None
            self.extend_selection_to(*hit, dragging=True)
            return

        if self._ext_selection_chars is not None:
            self.clear_extended_selection()

        # 新一次按下后，上一击的定时器不能再把画面带回拖选起点。
        self._click_timer.stop()
        self._click_snapshot = None
        self._press_pos = (click_x, click_y)

        # 检查是否点击在 checkpoint 标记上
        for marker_rect, line_idx, char_idx, cp_idx in self._checkpoint_hitboxes:
            if marker_rect.contains(click_x, click_y):
                self._pending_click = {
                    "type": "cp",
                    "line_idx": line_idx,
                    "char_idx": char_idx,
                    "cp_idx": cp_idx,
                }
                return

        # 检查字符文本点击 → 开始划词选择
        for char_rect, line_idx, char_idx in self._char_hitboxes:
            if char_rect.contains(click_x, click_y):
                self._focus_line_idx = line_idx
                self._focus_char_idx = char_idx
                self._focus_line_range_end = line_idx
                self._focus_char_range_end = char_idx
                self._focus_explicit = True
                self._focus_dragging = True
                self._pending_click = {
                    "type": "char",
                    "line_idx": line_idx,
                    "char_idx": char_idx,
                }
                self.update()
                return

        # 点击在行内空白区域：按水平距离找最近的 hitbox
        nearest = self._find_nearest_hitbox(click_x, click_y)
        if nearest:
            hit_type, line_idx, char_idx, cp_idx = nearest
            self._focus_line_idx = line_idx
            self._focus_char_idx = char_idx
            self._focus_line_range_end = line_idx
            self._focus_char_range_end = char_idx
            self._focus_explicit = True
            self._focus_dragging = True
            if hit_type == "cp":
                self._pending_click = {
                    "type": "cp",
                    "line_idx": line_idx,
                    "char_idx": char_idx,
                    "cp_idx": cp_idx,
                }
            else:
                self._pending_click = {
                    "type": "char",
                    "line_idx": line_idx,
                    "char_idx": char_idx,
                }
            self.update()
            return

        # 回退到行级别点击（纯空行或行间空隙）：根据 y 坐标反算行索引
        # 先清除旧快照（避免上次单击 300ms 计时器延迟触发 set_current_position）
        self._focus_line_idx = -1
        self._focus_char_idx = -1
        self._focus_line_range_end = -1
        self._focus_char_range_end = -1
        self._clear_click_snapshot()

        line_height = self._row_pitch()
        center_y = self._row_origin()
        clicked_line = self._scroll_center_line + (click_y - center_y) / line_height
        target_idx = int(round(clicked_line))
        total = len(self._project.sentences)
        if 0 <= target_idx < total:
            # 设置 focus 到目标行首位，走正常 pending_click 流程：
            # mouseReleaseEvent 会发出 char_selected(target_idx, 0)，
            # _on_char_selected 负责居中并通过 timing_service 向前找最近节奏点。
            self._focus_line_idx = target_idx
            self._focus_char_idx = 0
            self._focus_line_range_end = target_idx
            self._focus_char_range_end = 0
            self._focus_explicit = True
            self._focus_dragging = True
            self._pending_click = {
                "type": "char",
                "line_idx": target_idx,
                "char_idx": 0,
            }
        self.update()

    def mouseMoveEvent(self, a0: Optional[QMouseEvent]):
        """鼠标拖拽 → 扩展划词选择范围；边缘自动滚动。"""
        if not a0:
            return

        move_x = int(a0.position().x())
        move_y = int(a0.position().y())
        self._drag_scroll_mouse_y = move_y

        # Ctrl 跨字符多选：拖动只更新预览范围，松开时才提交。
        if self._ctrl_sel_active:
            press = self._ctrl_sel_press_pos
            if press is not None:
                dx = move_x - press[0]
                dy = move_y - press[1]
                if dx * dx + dy * dy > self._CLICK_MOVE_THRESHOLD * self._CLICK_MOVE_THRESHOLD:
                    self._ctrl_sel_moved = True
            hit = self._char_at_position(move_x, move_y)
            if hit is not None and hit != self._ctrl_sel_extent:
                self._ctrl_sel_extent = hit
                self.update()
            self._update_drag_autoscroll(move_y)
            return

        # 像素级防抖：移动超过阈值时清除待处理点击（说明用户是划词而非单击）
        if self._press_pos is not None and self._pending_click is not None:
            dx = move_x - self._press_pos[0]
            dy = move_y - self._press_pos[1]
            if dx * dx + dy * dy > self._CLICK_MOVE_THRESHOLD * self._CLICK_MOVE_THRESHOLD:
                self._pending_click = None

        if not self._focus_dragging:
            return

        hit = False
        for char_rect, line_idx, char_idx in self._char_hitboxes:
            if char_rect.contains(move_x, move_y):
                self._focus_line_range_end = line_idx
                self._focus_char_range_end = char_idx
                hit = True
                break
        if hit:
            self.update()

        self._update_drag_autoscroll(move_y)

    def _update_drag_autoscroll(self, move_y: int) -> None:
        """拖拽到预览上下边缘时启动/停止自动滚动（划词与 Ctrl 多选共用）。"""
        h = self.height()
        SCROLL_ZONE = 36
        new_dir = 0
        if self._project and self._project.sentences:
            total = len(self._project.sentences) - 1
            if move_y < SCROLL_ZONE and self._scroll_center_line > 0:
                new_dir = -1
            elif move_y > h - SCROLL_ZONE and self._scroll_center_line < total:
                new_dir = 1
        if new_dir != self._drag_scroll_direction:
            self._drag_scroll_direction = new_dir
            if new_dir != 0:
                self._take_over_scroll()
                self._drag_scroll_timer.start()
            else:
                self._drag_scroll_timer.stop()

    def _on_drag_scroll_tick(self):
        """拖拽边缘滚动：超出越多滚动越快。"""
        if (not self._focus_dragging and not self._ctrl_sel_active) or self._drag_scroll_direction == 0:
            self._drag_scroll_timer.stop()
            return
        h = self.height()
        SCROLL_ZONE = 36
        my = self._drag_scroll_mouse_y
        if self._drag_scroll_direction < 0:
            dist = SCROLL_ZONE - my
        else:
            dist = my - (h - SCROLL_ZONE)
        dist = max(0, min(dist, SCROLL_ZONE * 3))
        speed = 0.02 + (dist / SCROLL_ZONE) * 0.25
        delta = speed * self._drag_scroll_direction
        new_center = self._scroll_center_line + delta
        total = len(self._project.sentences) - 1 if self._project and self._project.sentences else 0
        new_center = max(0, min(float(total), new_center))
        if new_center != self._scroll_center_line:
            self._scroll_to_line(new_center)

    def _sync_selection_start(self, line_idx: int, char_idx: int) -> None:
        """从歌词顺序的第一个字开始打轴，保留选区方向和当前画面。"""
        self._suppress_click_recenter = True
        try:
            self.char_selected.emit(line_idx, char_idx)
            self.line_clicked.emit(line_idx)
        finally:
            self._suppress_click_recenter = False

    def mouseReleaseEvent(self, a0: Optional[QMouseEvent]):
        """鼠标释放 → 结束划词，或触发单击"""
        if not a0 or a0.button() != Qt.MouseButton.LeftButton:
            return

        # Ctrl+左键手势：松开才提交（单击切换 / 拖拽追加），不触发普通单击
        if self._ctrl_sel_active:
            self._finish_ctrl_selection(
                int(a0.position().x()), int(a0.position().y())
            )
            return
        if self._suppress_left_release:
            self._suppress_left_release = False
            self._pending_click = None
            self._press_pos = None
            return

        selection = self.get_normalized_selection() if self._focus_dragging else None
        shift_dragging = self._shift_dragging
        self._shift_dragging = False
        self._focus_dragging = False
        self._drag_scroll_timer.stop()
        self._drag_scroll_direction = 0

        # 双击的 Release #2：双击事件已处理，跳过一切单击逻辑
        if self._double_click_handled:
            self._double_click_handled = False
            self._pending_click = None
            self._press_pos = None
            return

        # 拖选跨过了字符边界。只在同一个字里移动仍按单击处理。
        if selection is not None and (shift_dragging or selection[:2] != selection[2:]):
            self._pending_click = None
            self._press_pos = None
            self._stop_scroll()
            if not self._disable_click_jump:
                self._sync_selection_start(*selection[:2])
            return

        if self._click_snapshot is not None:
            self._pending_click = None
            self._press_pos = None
            return

        # 如果有待处理点击 且 移动距离 < 阈值，立即执行单击
        if self._pending_click is not None and self._press_pos is not None:
            click = self._pending_click
            self._pending_click = None
            self._press_pos = None

            if not self._disable_click_jump:
                self._suppress_click_recenter = self._disable_click_recenter
                try:
                    if click["type"] == "cp":
                        self.checkpoint_clicked.emit(
                            click["line_idx"], click["char_idx"], click["cp_idx"]
                        )
                    elif click["type"] == "char":
                        self.char_selected.emit(click["line_idx"], click["char_idx"])
                        self.line_clicked.emit(click["line_idx"])
                finally:
                    self._suppress_click_recenter = False

                # 保存快照用于双击判断，300ms 后清除
                self._click_snapshot = click
                self._click_timer.start()
        else:
            # _pending_click 被拖拽检测清掉了，但 focus 已在 mousePressEvent
            # 里更新。用 focus 位置作为单击坐标，确保 current 域同步。
            if (
                not self._disable_click_jump
                and self._focus_line_idx >= 0
                and self._focus_char_idx >= 0
            ):
                self._suppress_click_recenter = self._disable_click_recenter
                try:
                    self.char_selected.emit(self._focus_line_idx, self._focus_char_idx)
                    self.line_clicked.emit(self._focus_line_idx)
                finally:
                    self._suppress_click_recenter = False
            self._pending_click = None
            self._press_pos = None

    def _clear_click_snapshot(self):
        """清除单击快照和相关定时器。

        300ms 超时 → 确认是单击而非双击，兜底同步 current 域到 focus 位置，
        防止期间有状态漂移。

        例外：当 focus 落在无 checkpoint 字符（cc=0 且非停顿点）时跳过同步，
        current 域已由 _on_char_selected 设置。
        """
        self._click_snapshot = None
        self._click_timer.stop()
        if self._focus_line_idx >= 0 and self._focus_char_idx >= 0:
            if self._project and self._focus_line_idx < len(self._project.sentences):
                sentence = self._project.sentences[self._focus_line_idx]
                if self._focus_char_idx < len(sentence.characters):
                    ch = sentence.characters[self._focus_char_idx]
                    if ch.check_count == 0 and not ch.is_sentence_end:
                        return
            self.set_current_position(self._focus_line_idx, self._focus_char_idx)

    def _emit_multi_line_action(self, action_type: str, start_line: int, start_char: int, end_line: int, end_char: int, singer_id: str = ""):
        """跨行选择操作：发射对应的多行信号（由 timing_interface 批量处理）。"""
        if action_type == "delete":
            self.delete_chars_multi_requested.emit(start_line, start_char, end_line, end_char)
        elif action_type == "singer":
            self.singer_change_multi_requested.emit(start_line, start_char, end_line, end_char, singer_id)

    def _show_context_menu(self, global_pos, click_x: int, click_y: int):
        """显示字符上下文菜单。"""
        if not self._project or not self._project.sentences:
            return

        target_line_idx = self._current_line_idx
        target_char_idx = self._current_char_idx
        for char_rect, line_idx, char_idx in self._char_hitboxes:
            if char_rect.contains(click_x, click_y):
                target_line_idx = line_idx
                target_char_idx = char_idx
                break
        else:
            # 未命中字符 hitbox：先试最近 hitbox（行内空白区域），
            # 再按 y 坐标反算行（纯空行 / 行间空隙）
            nearest = self._find_nearest_hitbox(click_x, click_y)
            if nearest:
                _, target_line_idx, target_char_idx, _ = nearest
            else:
                line_height = self._row_pitch()
                center_y = self._row_origin()
                clicked_line = self._scroll_center_line + (click_y - center_y) / line_height
                calc_idx = int(round(clicked_line))
                total = len(self._project.sentences)
                if 0 <= calc_idx < total:
                    target_line_idx = calc_idx
                    target_char_idx = 0
            # 右键非字符区域同步 focus 域（与左键回退路径一致，
            # 保证菜单关闭后 F4/F5 等操作指向正确位置）
            self._focus_line_idx = target_line_idx
            self._focus_char_idx = target_char_idx
            self._focus_line_range_end = target_line_idx
            self._focus_char_range_end = target_char_idx

        if target_line_idx < 0 or target_line_idx >= len(self._project.sentences):
            return

        # 上游评审：改走 char_selected 信号会触发完整选中副作用，这里只切换当前行，
        # 打轴位置不动。
        self.line_clicked.emit(target_line_idx)

        sentence = self._project.sentences[target_line_idx]
        if target_char_idx < 0:
            target_char_idx = 0
        if sentence.characters and target_char_idx >= len(sentence.characters):
            target_char_idx = len(sentence.characters) - 1

        self._current_line_idx = target_line_idx
        self._current_char_idx = target_char_idx

        # 右键落在选区之外：收起旧选区，把焦点移到目标字符，
        # 菜单按常规单字/单段选区语义工作（与常见 UI 行为一致）。
        if not self.selection_contains(target_line_idx, target_char_idx):
            self.clear_extended_selection()
            self._focus_line_idx = target_line_idx
            self._focus_char_idx = target_char_idx
            self._focus_line_range_end = target_line_idx
            self._focus_char_range_end = target_char_idx
            self._focus_explicit = False
        self.update()

        extended = self.is_extended_selection()
        ext_ranges = self.get_selected_char_ranges() if extended else []
        norm_sel = None if extended else self.get_normalized_selection()
        multi_line = norm_sel is not None and norm_sel[0] != norm_sel[2]
        sel_start = target_char_idx
        sel_end = target_char_idx
        in_selection = False
        if extended:
            in_selection = self.selection_contains(target_line_idx, target_char_idx)
        elif norm_sel is not None:
            sel_start = norm_sel[1]
            sel_end = norm_sel[3]
            if multi_line:
                in_selection = norm_sel[0] <= target_line_idx <= norm_sel[2]
            else:
                in_selection = (
                    target_line_idx == norm_sel[0]
                    and sel_start <= target_char_idx <= sel_end
                )

        delete_start = sel_start if in_selection else target_char_idx
        delete_end = sel_end + 1 if in_selection else target_char_idx + 1
        ext_scope = extended and in_selection

        menu = RoundMenu(parent=self)

        cut_action = Action(self.tr("剪切"), menu)
        cut_action.triggered.connect(self.cut_requested)
        menu.addAction(cut_action)
        copy_action = Action(self.tr("复制"), menu)
        copy_action.triggered.connect(self.copy_requested)
        menu.addAction(copy_action)
        paste_action = Action(self.tr("粘贴"), menu)
        paste_action.triggered.connect(self.paste_requested)
        menu.addAction(paste_action)
        paste_before_action = Action(self.tr("在此前粘贴"), menu)
        paste_before_action.triggered.connect(
            lambda checked=False: self.paste_before_requested.emit(target_line_idx, target_char_idx)
        )
        menu.addAction(paste_before_action)
        menu.addSeparator()

        if ext_scope:
            delete_action = Action(self.tr("删除字符"), menu)
            delete_action.triggered.connect(
                lambda checked=False: self.delete_selection_ranges_requested.emit(
                    list(ext_ranges)
                )
            )
            menu.addAction(delete_action)
        elif multi_line and in_selection:
            _dl_sl, _dl_sc, _dl_el, _dl_ec = norm_sel
            delete_action = Action(self.tr("删除字符"), menu)
            delete_action.triggered.connect(
                lambda checked=False: self._emit_multi_line_action(
                    "delete", _dl_sl, _dl_sc, _dl_el, _dl_ec
                )
            )
            menu.addAction(delete_action)
        else:
            delete_action = Action(self.tr("删除字符"), menu)
            delete_action.triggered.connect(
                lambda checked=False: self.delete_chars_requested.emit(
                    target_line_idx, delete_start, delete_end
                )
            )
            menu.addAction(delete_action)

        if ext_scope:
            delete_timestamp = Action(self.tr("删除所选范围时间戳"), menu)
            delete_timestamp.triggered.connect(
                lambda checked=False: self.selection_char_ranges_action.emit(
                    "clear_timestamps", list(ext_ranges)
                )
            )
        else:
            delete_timestamp = Action(self.tr("删除当前时间戳并回滚"), menu)
            delete_timestamp.triggered.connect(
                lambda checked=False: self.delete_timestamp_requested.emit(
                    target_line_idx, target_char_idx
                )
            )
        menu.addAction(delete_timestamp)

        insert_space_before_action = Action(self.tr("在此前插入空格"), menu)
        insert_space_before_action.triggered.connect(
            lambda checked=False: self._collapse_extended_then_emit(
                self.insert_space_before_requested,
                target_line_idx,
                target_char_idx,
                target_line_idx,
                target_char_idx,
            )
        )
        menu.addAction(insert_space_before_action)
        insert_space_after_action = Action(self.tr("在此后插入空格"), menu)
        insert_space_after_action.triggered.connect(
            lambda checked=False: self._collapse_extended_then_emit(
                self.insert_space_after_requested,
                target_line_idx,
                target_char_idx,
                target_line_idx,
                target_char_idx,
            )
        )
        menu.addAction(insert_space_after_action)
        menu.addSeparator()

        merge_line_idx = target_line_idx
        if extended and self._last_selected_char is not None:
            merge_line_idx = self._last_selected_char[0]
        merge_up_action = Action(self.tr("合并上一行"), menu)
        merge_up_action.setEnabled(merge_line_idx > 0)
        merge_up_action.triggered.connect(
            lambda checked=False: self._collapse_extended_then_emit(
                self.merge_line_up_requested,
                target_line_idx,
                target_char_idx,
                target_line_idx,
            )
        )
        menu.addAction(merge_up_action)

        delete_line_action = Action(self.tr("删除本行"), menu)
        delete_line_action.triggered.connect(
            lambda checked=False: self._collapse_extended_then_emit(
                self.delete_line_requested,
                target_line_idx,
                target_char_idx,
                target_line_idx,
            )
        )
        menu.addAction(delete_line_action)

        insert_blank_line_before_action = Action(self.tr("在此前插入空行"), menu)
        insert_blank_line_before_action.triggered.connect(
            lambda checked=False: self._collapse_extended_then_emit(
                self.insert_blank_line_before_requested,
                target_line_idx,
                target_char_idx,
                target_line_idx,
            )
        )
        menu.addAction(insert_blank_line_before_action)

        insert_blank_line_after_action = Action(self.tr("在此后插入空行"), menu)
        insert_blank_line_after_action.triggered.connect(
            lambda checked=False: self._collapse_extended_then_emit(
                self.insert_blank_line_requested,
                target_line_idx,
                target_char_idx,
                target_line_idx,
            )
        )
        menu.addAction(insert_blank_line_after_action)
        menu.addSeparator()

        add_checkpoint_action = Action(self.tr("增加节奏点"), menu)
        remove_checkpoint_action = Action(self.tr("减少节奏点"), menu)
        toggle_sentence_end_action = Action(self.tr("设置/取消停顿点"), menu)
        toggle_needs_guide_action = Action(self.tr("标记/取消导唱待办"), menu)
        if ext_scope:
            add_checkpoint_action.triggered.connect(
                lambda checked=False: self.selection_char_ranges_action.emit(
                    "add_checkpoint", list(ext_ranges)
                )
            )
            remove_checkpoint_action.triggered.connect(
                lambda checked=False: self.selection_char_ranges_action.emit(
                    "remove_checkpoint", list(ext_ranges)
                )
            )
            toggle_sentence_end_action.triggered.connect(
                lambda checked=False: self.selection_char_ranges_action.emit(
                    "toggle_sentence_end", list(ext_ranges)
                )
            )
            toggle_needs_guide_action.triggered.connect(
                lambda checked=False: self.selection_char_ranges_action.emit(
                    "toggle_needs_guide", list(ext_ranges)
                )
            )
        else:
            add_checkpoint_action.triggered.connect(
                lambda checked=False: self.add_checkpoint_requested.emit(
                    target_line_idx, target_char_idx
                )
            )
            remove_checkpoint_action.triggered.connect(
                lambda checked=False: self.remove_checkpoint_requested.emit(
                    target_line_idx, target_char_idx
                )
            )
            toggle_sentence_end_action.triggered.connect(
                lambda checked=False: self.toggle_sentence_end_requested.emit(
                    target_line_idx, target_char_idx
                )
            )
            toggle_needs_guide_action.triggered.connect(
                lambda checked=False: self.toggle_needs_guide_requested.emit(
                    target_line_idx, target_char_idx
                )
            )
        menu.addAction(add_checkpoint_action)
        menu.addAction(remove_checkpoint_action)
        menu.addAction(toggle_sentence_end_action)
        menu.addAction(toggle_needs_guide_action)
        menu.addSeparator()

        if ext_scope:
            singer_menu = RoundMenu(self.tr("设置演唱者"), self)
            default_singer = self._project.get_default_singer()
            default_action = Action(self.tr("默认演唱者"), singer_menu)
            default_action.triggered.connect(
                lambda checked=False, sid=default_singer.id: self.singer_change_ranges_requested.emit(
                    list(ext_ranges), sid
                )
            )
            singer_menu.addAction(default_action)
            singer_menu.addSeparator()
            for singer in self._project.singers:
                action = Action(singer.name, singer_menu)
                action.triggered.connect(
                    lambda checked=False, sid=singer.id: self.singer_change_ranges_requested.emit(
                        list(ext_ranges), sid
                    )
                )
                singer_menu.addAction(action)
            menu.addMenu(singer_menu)
        elif multi_line and in_selection:
            _dl_sl, _dl_sc, _dl_el, _dl_ec = norm_sel
            singer_menu = RoundMenu(self.tr("设置演唱者"), self)
            default_singer = self._project.get_default_singer()
            default_action = Action(self.tr("默认演唱者"), singer_menu)
            default_action.triggered.connect(
                lambda checked=False: self._emit_multi_line_action(
                    "singer", _dl_sl, _dl_sc, _dl_el, _dl_ec, singer_id=default_singer.id
                )
            )
            singer_menu.addAction(default_action)
            singer_menu.addSeparator()
            for singer in self._project.singers:
                action = Action(singer.name, singer_menu)
                action.triggered.connect(
                    lambda checked=False, sid=singer.id: self._emit_multi_line_action(
                        "singer", _dl_sl, _dl_sc, _dl_el, _dl_ec, singer_id=sid
                    )
                )
                singer_menu.addAction(action)
            menu.addMenu(singer_menu)
        else:
            singer_start = delete_start if in_selection else target_char_idx
            singer_end = delete_end - 1 if in_selection else target_char_idx
            singer_menu = RoundMenu(self.tr("设置演唱者"), self)
            default_singer = self._project.get_default_singer()
            default_action = Action(self.tr("默认演唱者"), singer_menu)
            default_action.triggered.connect(
                lambda checked=False: self.singer_change_requested.emit(
                    target_line_idx, singer_start, singer_end, default_singer.id
                )
            )
            singer_menu.addAction(default_action)
            singer_menu.addSeparator()
            for singer in self._project.singers:
                action = Action(singer.name, singer_menu)
                action.triggered.connect(
                    lambda checked=False, sid=singer.id: self.singer_change_requested.emit(
                        target_line_idx, singer_start, singer_end, sid
                    )
                )
                singer_menu.addAction(action)
            menu.addMenu(singer_menu)
        menu.exec(global_pos)

    def _adjacent_anchor(self, idx: int, *, forward: bool) -> int | None:
        """借用相邻完整行的时间。跨过无节奏点行时，沿途各行共享同一结果。"""
        if not self._project or not self._project.sentences:
            return None
        self._ensure_line_switch_points()
        if not self._line_switch_points:
            return None
        sentences = self._project.sentences
        cache = self._next_anchors if forward else self._prev_anchors
        step = 1 if forward else -1
        start = idx
        anchor = None
        while idx not in cache:
            neighbor = idx + step
            if not 0 <= neighbor < len(sentences):
                break
            stop, anchor = self._line_anchor(sentences[neighbor], forward=forward)
            if stop:
                break
            idx = neighbor
        else:
            anchor = cache[idx]

        # 仅缓存跨行查找；普通相邻行不会随播放在这里累积条目。
        if idx != start:
            cache.update(dict.fromkeys(range(start, idx + step, step), anchor))
        return anchor

    def _get_sentence_render_data(
        self, idx: int, sentence, main_fm, font_key: str, reference=None
    ) -> dict:
        """返回逐句渲染数据。

        渲染模型：
          - wipe 时间线的单位 = 一整行（sentence），与打轴的连词组解耦
          - 行内所有带 global_timestamps 的字符 + 行尾（is_sentence_end +
            global_sentence_end_ts）构成"锚点"
          - 相邻锚点之间的所有字符（含无时间戳的）按字符像素宽度加权线性插值
            分配 wipe 区间——解决等字符数分配导致的宽度/节奏不匹配跳变；
            空格等零墨水的无渲染字符权重为 0（零时长窗口），不占用走字时长
          - 首锚之前 / 末锚之后的字符贴首/末锚（wipe 恒 0 或 1）
          - linked_to_next 只影响视觉渲染层（连词不拆字画），不参与 wipe 计算

        缓存策略：
          - 每行有自己的版本号，只有数据改变的行才重新计算
          - 全局版本号用于字体变化等全局刷新
        """
        # 局部版本仅描述编辑轴。参考轴的跨行锚点也只依赖它自己，
        # 切轴、参考内容变化或整体排版变化统一由全局版本/清缓存处理。
        line_version = self._line_versions.get(idx, 0) if reference is None else 0
        cache_key = (idx, font_key if reference is None else "ref:" + reference.id)
        entry = self._sentence_cache.get(cache_key)
        if entry and entry["v"] == line_version and entry["gv"] == self._global_version:
            self._sentence_cache.move_to_end(cache_key)
            return entry

        _perf_start = time.perf_counter() if perf_enabled() else None
        chars = sentence.chars
        characters = sentence.characters
        n_chars = len(chars)

        # IPA 和组合字符按字形轮廓计算墨水边界。
        char_uses_ipa: list[bool] = [False] * n_chars
        if n_chars:
            from strange_uta_game.backend.infrastructure.parsers.ipa import (
                find_ipa_words,
            )

            offsets = chars_to_offsets(chars)
            for a, b, _w in find_ipa_words(sentence.text):
                i0 = offset_to_index(offsets, a)
                i1 = offset_to_index(offsets, b - 1)
                for ci in range(i0, min(i1 + 1, n_chars)):
                    char_uses_ipa[ci] = True
            for ci, ch in enumerate(chars):
                if len(ch) > 1:
                    char_uses_ipa[ci] = True

        # 字符像素宽度（初始为字符本身的 advance width，含侧 bearings/字间距）
        # 同时计算字符的"墨水"边界—— wipe 严格按墨水边界裁剪，不再扫过
        # 字形周围的透明像素；连词框取真实墨水并集（含上下附加符）。
        fm_ruby = self._fm_ruby
        char_widths = []
        # char_ink_offsets[ci] = ink_left（相对 drawText 的 x）
        # char_ink_widths[ci]  = ink 实际像素宽度
        # 空白字符 ink_width = 0，wipe 时跳过裁剪绘制（视觉上保留空白等待）。
        char_ink_offsets: list[float] = []
        char_ink_widths: list[float] = []
        char_advances: list[float] = []
        # 行墨水上下界（相对 y_center；在下方首遍循环内累计，缓存于 entry，
        # paintEvent 不再每帧重算）。初值必须取「无墨水」哨兵，最后才回退
        # 字体盒——否则普通假名行的墨水会被放大到 ascent/descent，节奏点、
        # 打轴指示线、选区/hitbox 和分色色带随之整体偏移（非 IPA 回归）。
        line_ink_top = float("inf")
        line_ink_bottom = float("-inf")
        has_line_ink = False
        measure = self._measure_char[font_key]
        for ci, ch in enumerate(chars):
            char_w, adv, ink_off, ink_w, ink_top, ink_bottom = measure(ch, char_uses_ipa[ci])
            char_widths.append(char_w)
            char_advances.append(adv)
            char_ink_offsets.append(ink_off)
            char_ink_widths.append(ink_w)
            if ink_top is not None and ink_bottom is not None:
                has_line_ink = True
                if line_ink_top > ink_top:
                    line_ink_top = ink_top
                if line_ink_bottom < ink_bottom:
                    line_ink_bottom = ink_bottom
        # 整行无可绘制墨水（空行/纯空白/孤立附加符）：回退字体盒
        if not has_line_ink:
            line_ink_top = -main_fm.ascent()
            line_ink_bottom = main_fm.descent()

        # ---------- 连词组（仅用于视觉层，与 wipe 计算无关） ----------
        char_groups: list = []
        cur_grp: Optional[list] = None
        for ci in range(n_chars):
            if cur_grp is None:
                cur_grp = [ci]
                char_groups.append(cur_grp)
            elif ci > 0 and characters[ci - 1].linked_to_next:
                cur_grp.append(ci)
            else:
                cur_grp = [ci]
                char_groups.append(cur_grp)

        linked_leader_groups: dict = {}
        linked_non_leader: set = set()
        for group in char_groups:
            if len(group) > 1:
                linked_leader_groups[group[0]] = group
                linked_non_leader.update(group[1:])

        # 连词组：将合并后的 ruby 宽度平均分配到组内每个字符
        for leader_ci, group in linked_leader_groups.items():
            merged_ruby_text = ""
            for _gci in group:
                _r = characters[_gci].ruby
                if _r:
                    merged_ruby_text += _r.text
            if merged_ruby_text:
                merged_ruby_w = self._ruby_advance(merged_ruby_text)
                group_total_char_w = sum(char_widths[g] for g in group)
                # 确保组的总宽度 >= 合并后ruby的宽度
                target_total_w = max(group_total_char_w, merged_ruby_w)
                # 将宽度平均分配到组内每个字符
                per_char_w = target_total_w / len(group)
                for g in group:
                    char_widths[g] = max(char_widths[g], per_char_w)

        # 单字符：确保宽度 >= ruby宽度（跳过连词组成员，已由连词组逻辑处理）
        for ci, ch in enumerate(chars):
            if ci in linked_leader_groups or ci in linked_non_leader:
                continue  # 连词组成员已处理
            ruby = characters[ci].ruby
            if ruby:
                ruby_w = self._ruby_advance(ruby.text)
                char_widths[ci] = max(char_widths[ci], ruby_w)

        # 确保字符宽度 >= CP标记总宽度（避免CP标记重叠）
        # 停顿点marker独立于普通marker，在字符右侧扩展半字符宽度
        end_sentence_w: dict[int, int] = {}
        for ci, ch_obj in enumerate(characters):
            if ch_obj.check_count:
                total_cp_w = sum(
                    self._marker_widths[self._checkpoint_symbol(cp, cp < len(ch_obj.global_timestamps))]
                    for cp in range(ch_obj.check_count)
                )
                char_widths[ci] = max(char_widths[ci], total_cp_w)
            # 停顿点字符扩展一个全角汉字宽度的一半用于放置停顿点marker（单独追踪，不混入 char_widths）
            if ch_obj.is_sentence_end:
                end_sentence_w[ci] = main_fm.horizontalAdvance("一") // 2

        # 参考轴不画节奏点，按文字本身排版。跨行走字锚点只能借本轴的相邻行。
        if reference is not None:
            end_sentence_w.clear()
            if not self._reference_ruby:
                char_widths = [advance or width for advance, width in zip(char_advances, char_widths)]

        def adjacent(forward: bool):
            if reference is None:
                return self._adjacent_anchor(idx, forward=forward)
            step = 1 if forward else -1
            i = idx + step
            while 0 <= i < len(reference.sentences):
                stop, value = self._line_anchor(reference.sentences[i], forward=forward)
                if stop:
                    return value
                i += step
            return None

        # ---------- wipe 时间线（离散字符开始时间模型） ----------
        # 每个字符的 wipe 开始时间 = 该字符第一个 cp 的时间戳（global_timestamps[0]）。
        # 字符 wipe 结束时间 = 同句子内下一个有 start_ts 的字符的开始时间；
        # 若后面无 start_ts，则使用停顿点时间戳（global_sentence_end_ts）。
        # 中间无 timestamp 的字符与上一个有 timestamp 的字符连读，共享同一段 wipe。
        # 一行可能含多个句子（多个 is_sentence_end），各句子独立计算段。
        start_times: dict[int, int] = {}
        for ci, ch in enumerate(characters):
            if ch.global_timestamps:
                start_times[ci] = int(ch.global_timestamps[0])

        # 按 is_sentence_end 拆分为句子范围 [(sent_start, sent_end)]，含边界
        sent_ranges: list[tuple[int, int]] = []
        s_start = 0
        for ci, ch in enumerate(characters):
            if ch.is_sentence_end:
                sent_ranges.append((s_start, ci))
                s_start = ci + 1
        if s_start < n_chars:
            sent_ranges.append((s_start, n_chars - 1))

        # 预处理：为行尾非停顿点的情况准备右边界
        # 如果最后一个 sent_range 的最后一个字符不是停顿点，去下一行借时间戳
        fallback_sentence_end_ts: Optional[int] = None
        uses_duration = False
        if sent_ranges:
            last_sent_start, last_sent_end = sent_ranges[-1]
            last_char = characters[last_sent_end]
            if not last_char.is_sentence_end:
                next_ts = adjacent(True)
                if next_ts is not None:
                    fallback_sentence_end_ts = next_ts
                else:
                    uses_duration = True
                    if self._duration_ms > 0:
                        fallback_sentence_end_ts = self._duration_ms

        char_wipe_times: dict = {}
        # ---------- 合并段锚点组（多cp leader + 后随 cc=0 字符） ----------
        # 当 leader 有 >=2 个时间戳且其段内后随字符全为 cc=0 时，把整段
        # （leader+followers）的 ink 合并成一条轴，用 [gts..., end_ts] 锚点走完；
        # 各锚点段的推进量按 leader 的 ruby 部件宽度加权（数量匹配时）。
        # seg_anchor_groups[leader_ci] = {anchors, ink_offsets, total_ink, part_ws}
        seg_anchor_groups: dict[int, dict] = {}
        seg_member_to_leader: dict[int, int] = {}
        _prev_line_last_ts: Optional[int] = None  # lazy-loaded，仅行首无 leader 时使用
        for sent_start, sent_end in sent_ranges:
            # 句子内有 start_ts 的 leader 字符索引
            leaders = [ci for ci in range(sent_start, sent_end + 1) if ci in start_times]
            if not leaders:
                # 整句无时间戳，仅发生在行首。
                # 只收集行首连续的 cc=0 字符；遇到第一个 cc>0 的字符立即停止，
                # 剩余字符回到老算法（无 char_wipe_times，显示 base color）。
                no_cc_end = sent_start
                for ci in range(sent_start, sent_end + 1):
                    if characters[ci].check_count == 0:
                        no_cc_end = ci + 1
                    else:
                        break
                if no_cc_end <= sent_start:
                    continue  # 行首第一个字符就有 cc，无需处理
                # 终点：优先取本句停顿点字符自身的 sentence_end_ts（cc=0 + is_sentence_end 场景），
                # 其次找本行后续第一个有时间戳字符的 ts，最后回落到 fallback
                end_ts_nl: Optional[int] = None
                sent_end_char = characters[sent_end]
                if sent_end_char.is_sentence_end and sent_end_char.global_sentence_end_ts is not None:
                    end_ts_nl = int(sent_end_char.global_sentence_end_ts)
                if end_ts_nl is None:
                    for ci in range(sent_end + 1, n_chars):
                        if ci in start_times:
                            end_ts_nl = start_times[ci]
                            break
                if end_ts_nl is None:
                    end_ts_nl = fallback_sentence_end_ts
                if end_ts_nl is None:
                    continue
                if _prev_line_last_ts is None:
                    _prev_line_last_ts = adjacent(False)
                if _prev_line_last_ts is None:
                    continue  # 上一行未完整打轴或不存在，无有效起点，不 wipe
                start_ts_nl = _prev_line_last_ts
                if end_ts_nl <= start_ts_nl:
                    continue
                for ci, win in zip(
                    range(sent_start, no_cc_end),
                    _weighted_wipe_windows(
                        char_widths,
                        char_ink_widths,
                        range(sent_start, no_cc_end),
                        start_ts_nl,
                        end_ts_nl,
                    ),
                ):
                    char_wipe_times[ci] = win
                continue

            for i, leader in enumerate(leaders):
                next_leader = leaders[i + 1] if i + 1 < len(leaders) else None
                seg_end = (next_leader - 1) if next_leader is not None else sent_end

                if next_leader is not None:
                    end_ts = start_times[next_leader]
                else:
                    # 句子最后一段：找 sentence_end_ts
                    end_ts = None
                    for ci in range(leader, sent_end + 1):
                        if characters[ci].is_sentence_end and characters[ci].global_sentence_end_ts is not None:
                            end_ts = int(characters[ci].global_sentence_end_ts)
                            break
                if end_ts is None:
                    end_ts = fallback_sentence_end_ts
                if end_ts is None or end_ts <= start_times[leader]:
                    continue

                # 整体：leader + 它后面的无 ts 字符，按像素宽度加权从左到右分配时间；
                # 空格等零墨水字符不占走字时长（零时长窗口），时长由可见字符瓜分。
                for ci, win in zip(
                    range(leader, seg_end + 1),
                    _weighted_wipe_windows(
                        char_widths,
                        char_ink_widths,
                        range(leader, seg_end + 1),
                        start_times[leader],
                        end_ts,
                    ),
                ):
                    char_wipe_times[ci] = win

                # 合并段锚点组：leader 有 >=2 个时间戳、后随组员全为 cc=0 时，
                # 把该段 ink 合并成一条轴，用 [gts..., end_ts] 走完（替代上面按
                # 像素切窗口的模型；char_wipe_times 保留作兜底）。
                # 典型场景：{今||[ts1]い|[ts2]ま}、 ——今按い/ま checkpoint 走字，
                # 顿号填补今与下一个 leader 之间的间隙。
                _gts = [int(t) for t in characters[leader].global_timestamps]
                if (
                    len(_gts) >= 2
                    and seg_end > leader
                    and all(
                        characters[ci].check_count == 0
                        for ci in range(leader + 1, seg_end + 1)
                    )
                    and all(_gts[k] < _gts[k + 1] for k in range(len(_gts) - 1))
                    and end_ts > _gts[-1]
                ):
                    _anchors = _gts + [int(end_ts)]
                    _ink_offsets: dict[int, int] = {}
                    _cum_ink = 0
                    for ci in range(leader, seg_end + 1):
                        _ink_offsets[ci] = _cum_ink
                        _cum_ink += char_ink_widths[ci]
                    if _cum_ink > 0:
                        # ruby 部件宽度（数量与锚点段数匹配时按部件宽度推进）
                        _part_ws: Optional[list[int]] = None
                        _l_ruby = characters[leader].ruby
                        if _l_ruby and _l_ruby.parts and len(_l_ruby.parts) == len(_anchors) - 1:
                            _part_ws = [
                                self._ruby_advance(p.text) for p in _l_ruby.parts
                            ]
                        seg_anchor_groups[leader] = {
                            "anchors": _anchors,
                            "ink_offsets": _ink_offsets,
                            "total_ink": _cum_ink,
                            "part_ws": _part_ws,
                        }
                        for ci in range(leader, seg_end + 1):
                            seg_member_to_leader[ci] = leader

            # 句子内第一个 leader 之前的无 ts 字符
            first_leader = leaders[0]
            if first_leader > sent_start:
                # 收集句首连续 cc=0 字符；遇第一个 cc>0 立即停止
                no_cc_end = sent_start
                for ci in range(sent_start, first_leader):
                    if characters[ci].check_count == 0:
                        no_cc_end = ci + 1
                    else:
                        break

                # 确定起始锚点：
                #   sent_start == 0（行首句）→ 借上一行末尾时间戳
                #   sent_start  > 0（行中句）→ 借上一句 global_sentence_end_ts
                if no_cc_end > sent_start:
                    _start_anchor: Optional[int] = None
                    if sent_start == 0:
                        if _prev_line_last_ts is None:
                            _prev_line_last_ts = adjacent(False)
                        _start_anchor = _prev_line_last_ts
                    else:
                        prev_end_ts = characters[sent_start - 1].global_sentence_end_ts
                        if prev_end_ts is not None:
                            _start_anchor = int(prev_end_ts)
                    if _start_anchor is None:
                        no_cc_end = sent_start  # 无有效锚点，不 wipe

                # 将 cc=0 字符分配到 [_start_anchor, first_leader_ts]
                old_algo_start = sent_start
                if no_cc_end > sent_start:
                    _end_nl = start_times[first_leader]
                    if _end_nl > _start_anchor:  # type: ignore[operator]
                        for ci, win in zip(
                            range(sent_start, no_cc_end),
                            _weighted_wipe_windows(
                                char_widths,
                                char_ink_widths,
                                range(sent_start, no_cc_end),
                                _start_anchor,  # type: ignore[arg-type]
                                _end_nl,
                            ),
                        ):
                            char_wipe_times[ci] = win
                    old_algo_start = no_cc_end

                # 剩余 pre-leader 字符（cc>0 未打轴）：
                # 老算法——按像素宽度加权分配到 first_leader 的 wipe 窗口内
                # （权重含 leader 自身，但只回写 pre-leader 字符的窗口）
                if old_algo_start < first_leader and first_leader in char_wipe_times:
                    leader_start_ts, leader_end_ts = char_wipe_times[first_leader]
                    for ci, win in zip(
                        range(old_algo_start, first_leader),
                        _weighted_wipe_windows(
                            char_widths,
                            char_ink_widths,
                            range(old_algo_start, first_leader + 1),
                            leader_start_ts,
                            leader_end_ts,
                        ),
                    ):
                        char_wipe_times[ci] = win

        # ---------- 每字符的 part 锚点序列（用于 check_count>=2 的多 checkpoint 字符） ----------
        # char_part_anchors[ci] = [ts_0, ts_1, ..., ts_N]，N = part 数
        #   - 仅在 ch.global_timestamps 数量 >= 2 时构造（即 check_count>=2 且至少打了 2 个轴）
        #   - 末尾的 ts_N 取 char_wipe_times[ci][1]（沿用现状的回退链：下一字符 ts[0] /
        #     global_sentence_end_ts / 下一行首 ts / _duration_ms）
        #   - ruby.parts 数与 check_count 不匹配也启用：渲染层会按 ruby 文本像素 N 等分回退
        char_part_anchors: dict[int, list[int]] = {}
        for ci, ch_obj in enumerate(characters):
            gts = list(ch_obj.global_timestamps)
            if len(gts) < 2:
                continue
            wt = char_wipe_times.get(ci)
            if not wt:
                continue
            seg_end_ts = wt[1]
            # 末尾锚点必须严格大于倒数第二个，否则视为脏数据，跳过
            if seg_end_ts <= gts[-1]:
                continue
            char_part_anchors[ci] = gts + [int(seg_end_ts)]

        # ---------- Ruby 整串墨水边界缓存 ----------
        # 单字符 ruby：ruby.text 整串的墨水盒；连词组 ruby：组内所有
        # ruby.text 拼接后整串的墨水盒。IPA/多码点簇用矢量轮廓（含 GPOS
        # 定位的附加符，tightBoundingRect 在 Windows 上会漏算），普通注音
        # 沿用 tightBoundingRect 像素口径。
        # 返回 (ink_left, ink_width, ink_top, ink_bottom)——top/bottom 相对
        # 基线（负=上方），wipe 裁剪与连词框几何用；无墨水时为 (0,0,0,0)。
        char_ruby_ink: dict[int, tuple[float, float, float, float]] = {}
        group_ruby_ink: dict[int, tuple[float, float, float, float]] = {}

        for ci, ch_obj in enumerate(characters):
            if ci in linked_leader_groups or ci in linked_non_leader:
                continue
            ruby = ch_obj.ruby
            if ruby and ruby.text:
                char_ruby_ink[ci] = self._measure_ruby_ink(ruby.text)
        for leader_ci, group in linked_leader_groups.items():
            merged_text = ""
            for _gci in group:
                _r = characters[_gci].ruby
                if _r:
                    merged_text += _r.text
            if merged_text:
                group_ruby_ink[leader_ci] = self._measure_ruby_ink(merged_text)

        char_ruby_timed_spans, group_ruby_timed_spans = _ruby_timed_span_maps(
            fm_ruby, characters, linked_leader_groups, linked_non_leader
        )

        # ---------- 连词框纵向几何（全行统一）----------
        # 历史行为：框顶/框高一律取字体盒（ruby_y - ascent - 1，height + 2），
        # 同行所有框高度一致——这是日语注音框的既视感基线。改按逐组墨水后
        # そう / ふ|た / り 相邻框高低不一（回归，用户报告），IPA 行 ˈgru / ʂɨ
        # 同理。修复：默认恢复字体盒，仅当**本行**任一注音的墨水越出字体盒
        # （叠加附加符/声调条）时按行统一扩张——保持「同行同高」。
        # 先取界（无填充），后统一 ±1 填充：墨水在盒内时结果与历史值逐像素
        # 相同（-ascent-1 / height-ascent+1），不会因填充把盒内墨水又顶出去。
        _box_top = -fm_ruby.ascent()
        _box_bottom = fm_ruby.height() - fm_ruby.ascent()
        for _ink in char_ruby_ink.values():
            _box_top = min(_box_top, _ink[2])
            _box_bottom = max(_box_bottom, _ink[3])
        for _ink in group_ruby_ink.values():
            _box_top = min(_box_top, _ink[2])
            _box_bottom = max(_box_bottom, _ink[3])
        ruby_frame_top_off = _box_top - 1
        ruby_frame_bottom_off = _box_bottom + 1

        # ---------- 连词组 ruby 的分段 wipe 时间轴 ----------
        # 连词组的 ruby 横跨整个组（如「明日」中「日」无节奏点，与「明」合并重分配
        # 区间）。ruby 的假名边界必须来自各成员**实际打轴的** global_timestamps，
        # 而非成员主文字 wipe 窗口的末端——后者可能是重分配出来的临时分割点
        # （明的主文字在组中段就走完，若用它当 ruby 末锚点，あした 会在「明」走完时
        # 就全部走完，丢失「日」对应的时长）。
        #
        # 做法：把组内所有成员的 (mora 时间戳, mora 墨水 advance) 按序摊平，相邻时间戳
        # 即段边界；**最后一段延伸到整组真正的结束时间**（组尾成员 wipe 终点）。
        # 空 part（advance=0）消耗时间但不推进墨水；段间空隙保持不推进。
        group_ruby_wipe: dict[int, list[tuple[int, int, float, float]]] = {}
        for leader_ci, group in linked_leader_groups.items():
            # 组真正的结束时间：组尾成员主文字 wipe 终点（无则回退到组内最大终点）
            group_end: int | None = None
            _gw_last = char_wipe_times.get(group[-1])
            if _gw_last:
                group_end = _gw_last[1]
            else:
                for gci in group:
                    _wt = char_wipe_times.get(gci)
                    if _wt and (group_end is None or _wt[1] > group_end):
                        group_end = _wt[1]
            # 摊平各成员的 mora：(时间戳, 墨水 advance)
            flat: list[tuple[int, float]] = []
            for gci in group:
                ruby = characters[gci].ruby
                if not ruby or not ruby.text:
                    continue
                gts = list(characters[gci].global_timestamps)
                parts = ruby.parts if ruby.parts else []
                if gts and len(parts) == len(gts):
                    for _ts, _p in zip(gts, parts):
                        flat.append((int(_ts), float(self._ruby_advance(_p.text))))
                elif gts:
                    # parts 数与时间戳数不一致：整串 advance 等分到各时间戳
                    _per = float(self._ruby_advance(ruby.text)) / len(gts)
                    for _ts in gts:
                        flat.append((int(_ts), _per))
                else:
                    # 成员无自身节奏点但带 ruby：以其主文字 wipe 起点为锚整段推进
                    _wt = char_wipe_times.get(gci)
                    if _wt:
                        flat.append(
                            (_wt[0], float(self._ruby_advance(ruby.text)))
                        )
            if not flat or group_end is None:
                continue
            # 时间戳须单调（防脏数据）；末锚点延伸到 group_end
            flat.sort(key=lambda it: it[0])
            total_w = sum(w for _, w in flat)
            if total_w <= 0:
                continue
            segs: list[tuple[int, int, float, float]] = []
            cum = 0.0
            for i, (_ts, _w) in enumerate(flat):
                t0 = _ts
                t1 = flat[i + 1][0] if i + 1 < len(flat) else group_end
                if t1 < t0:
                    t1 = t0
                w0 = cum / total_w
                cum += _w
                segs.append((t0, t1, w0, cum / total_w))
            group_ruby_wipe[leader_ci] = segs

        # 用已经算好的走字时间，包含借自相邻行或音频时长的边界。
        # 不能假设文本首尾字符就是时间最早和最晚的字符。
        wipe_span = None
        if char_wipe_times:
            first_ms = min(start for start, _ in char_wipe_times.values())
            last_ms = max(end for _, end in char_wipe_times.values())
            for segments in group_ruby_wipe.values():
                first_ms = min(first_ms, segments[0][0])
                last_ms = max(last_ms, segments[-1][1])
            wipe_span = (first_ms, last_ms)

        entry = {
            "v": line_version,
            "gv": self._global_version,
            "fk": font_key,
            "uses_duration": uses_duration,
            "char_widths": char_widths,
            "char_ink_offsets": char_ink_offsets,
            "char_ink_widths": char_ink_widths,
            "char_advances": char_advances,
            "char_uses_ipa": char_uses_ipa,
            "line_ink_top": line_ink_top,
            "line_ink_bottom": line_ink_bottom,
            "end_sentence_w": end_sentence_w,
            "total_text_width": sum(char_widths) + sum(end_sentence_w.values()),
            "char_wipe_times": char_wipe_times,
            "wipe_span": wipe_span,
            "linked_leader_groups": linked_leader_groups,
            "linked_non_leader": linked_non_leader,
            "char_part_anchors": char_part_anchors,
            "seg_anchor_groups": seg_anchor_groups,
            "seg_member_to_leader": seg_member_to_leader,
            "char_ruby_ink": char_ruby_ink,
            "group_ruby_ink": group_ruby_ink,
            "ruby_frame_top_off": ruby_frame_top_off,
            "ruby_frame_bottom_off": ruby_frame_bottom_off,
            "char_ruby_timed_spans": char_ruby_timed_spans,
            "group_ruby_timed_spans": group_ruby_timed_spans,
            "group_ruby_wipe": group_ruby_wipe,
        }
        self._sentence_cache[cache_key] = entry
        self._sentence_cache.move_to_end(cache_key)
        if len(self._sentence_cache) > self._MAX_CACHED_LAYOUTS:
            self._sentence_cache.popitem(last=False)
        if _perf_start is not None:
            log_elapsed(
                "preview.render_data",
                _perf_start,
                8,
                line=idx,
                chars=n_chars,
                font=font_key,
                linked_groups=len(linked_leader_groups),
                anchors=len(start_times),
                cache=len(self._sentence_cache),
            )
        return entry

    def _find_nearest_hitbox(self, click_x: int, click_y: int) -> tuple[str, int, int, int | None] | None:
        """在行内空白区域找水平距离最近的 hitbox

        Returns:
            (hit_type, line_idx, char_idx, cp_idx) 或 None
        """
        # 收集所有 hitbox（字符和 checkpoint），按行分组
        line_hitboxes: dict[int, list[tuple[QRect, str, int, int, int | None]]] = {}
        for char_rect, line_idx, char_idx in self._char_hitboxes:
            if line_idx not in line_hitboxes:
                line_hitboxes[line_idx] = []
            line_hitboxes[line_idx].append((char_rect, "char", line_idx, char_idx, None))
        for marker_rect, line_idx, char_idx, cp_idx in self._checkpoint_hitboxes:
            if line_idx not in line_hitboxes:
                line_hitboxes[line_idx] = []
            line_hitboxes[line_idx].append((marker_rect, "cp", line_idx, char_idx, cp_idx))

        # 找到点击所在的行（垂直范围内）
        for line_idx, hitboxes in line_hitboxes.items():
            if not hitboxes:
                continue
            # 检查是否在行内垂直范围内
            first_rect = hitboxes[0][0]
            rect_top = first_rect.top()
            rect_bottom = first_rect.bottom()
            if not (rect_top <= click_y <= rect_bottom):
                continue
            # 在该行内找水平距离最近的 hitbox
            min_dist = float('inf')
            nearest = None
            for rect, hit_type, li, ci, cpi in hitboxes:
                # 计算水平距离
                if click_x < rect.left():
                    dist = rect.left() - click_x
                elif click_x > rect.right():
                    dist = click_x - rect.right()
                else:
                    dist = 0
                if dist < min_dist:
                    min_dist = dist
                    nearest = (hit_type, li, ci, cpi)
            return nearest
        return None

    def mouseDoubleClickEvent(self, a0: Optional[QMouseEvent]):
        """双击 → 跳转到时间戳"""
        if not a0 or not self._project or not self._project.sentences:
            return
        if a0.button() == Qt.MouseButton.MiddleButton:
            return
        if self._in_singer_label_column(a0.position().x()):
            self._suppress_left_release = a0.button() == Qt.MouseButton.LeftButton
            return

        click_x = int(a0.position().x())
        click_y = int(a0.position().y())

        # Ctrl+左键属于跨字符多选手势，不参与双击跳转
        if a0.modifiers() & Qt.KeyboardModifier.ControlModifier:
            return

        if (
            a0.button() == Qt.MouseButton.LeftButton
            and a0.modifiers() & Qt.KeyboardModifier.ShiftModifier
        ):
            # Qt 用双击事件代替第二次按下，Shift 仍然只改变选区终点。
            self.mousePressEvent(a0)
            return

        # 双击时停止单击定时器
        self._click_timer.stop()
        # 标记双击已处理，防止随后的 Release #2 触发单击逻辑（Qt 双击序列：
        # Press→Release→DblClick→Release，Release #2 需要跳过）
        self._double_click_handled = True

        # 双击同样受"禁用点击时居中"控制：seek 信号链路同步执行，
        # 在窗口内置位即可抑制随后的 scroll_current_line_to_center。
        self._suppress_click_recenter = self._disable_click_recenter
        try:
            # 优先使用快照判断双击目标（快照在单击时锁定，避免居中导致 hitbox 变化）
            # 禁用单击跳转时不使用快照，直接走当前 hitbox 判断
            if not self._disable_click_jump and self._click_snapshot is not None:
                snapshot = self._click_snapshot
                self._click_snapshot = None
                if snapshot["type"] == "cp":
                    self.seek_to_checkpoint_requested.emit(
                        snapshot["line_idx"], snapshot["char_idx"], snapshot["cp_idx"]
                    )
                    return
                elif snapshot["type"] == "char":
                    self.seek_to_char_requested.emit(
                        snapshot["line_idx"], snapshot["char_idx"]
                    )
                    return

            # 快照不存在时（如禁用单击跳转），回退到当前 hitbox 判断
            for marker_rect, line_idx, char_idx, cp_idx in self._checkpoint_hitboxes:
                if marker_rect.contains(click_x, click_y):
                    self.seek_to_checkpoint_requested.emit(line_idx, char_idx, cp_idx)
                    return

            for char_rect, line_idx, char_idx in self._char_hitboxes:
                if char_rect.contains(click_x, click_y):
                    self.seek_to_char_requested.emit(line_idx, char_idx)
                    return

            # 双击在行内空白区域：按水平距离找最近的 hitbox
            nearest = self._find_nearest_hitbox(click_x, click_y)
            if nearest:
                hit_type, line_idx, char_idx, cp_idx = nearest
                if hit_type == "cp":
                    self.seek_to_checkpoint_requested.emit(line_idx, char_idx, cp_idx)
                else:
                    self.seek_to_char_requested.emit(line_idx, char_idx)
                return
        finally:
            self._suppress_click_recenter = False

    def _compute_guide_alpha(self, characters, cursor_idx: int) -> dict:
        """走字预览指引：返回 ``char_pos -> 不透明度(alphaF)`` 映射。

        以选中的节奏点所在字 ``cursor_idx`` 为锚，而非时间戳分布——
        "用户正在打哪个字"的唯一真相来源是打轴位置，回跳/seek/跳着打都能正确跟随。

        分群：每个 ``check_count > 0`` 的字符开启一个新字群，其后紧邻的
        ``check_count == 0``（无 cc，不单独打轴）字符并入该字群——即"上一个打的字
        与当前打的字之间不需要打的字"会被组合进同一个字群。

        再按光标所在字群相对位置上色（分色由 ``_draw_split_text`` 负责），
        不透明度由用户自定义的 ``set_preview_guide_config`` 提供。
        """
        groups: list[list[int]] = []
        char_to_group: dict[int, int] = {}
        cur: Optional[list[int]] = None
        for ci, ch in enumerate(characters):
            if ch.check_count > 0:
                cur = [ci]
                groups.append(cur)
            elif cur is not None:
                cur.append(ci)
            else:
                cur = [ci]
                groups.append(cur)
            char_to_group[ci] = len(groups) - 1
        if not groups:
            return {}

        ci_clamped = max(0, min(cursor_idx, len(characters) - 1))
        cur_gi = char_to_group.get(ci_clamped, 0)

        alpha: dict[int, float] = {}
        if self._guide_curr_enabled:
            for ci in groups[cur_gi]:
                alpha[ci] = self._guide_curr_alpha
        if self._guide_prev_enabled and cur_gi - 1 >= 0:
            for ci in groups[cur_gi - 1]:
                alpha[ci] = self._guide_prev_alpha
        if self._guide_next_enabled and cur_gi + 1 < len(groups):
            for ci in groups[cur_gi + 1]:
                alpha[ci] = self._guide_next_alpha
        return alpha

    def _checkpoint_symbol(self, index: int, timed: bool) -> str:
        markers = self._checkpoint_markers
        if index == 0:
            return markers["cp_first_timed" if timed else "cp_first_empty"]
        return markers["cp_multi_timed" if timed else "cp_multi_empty"]

    def _row_geometry(
        self, idx: int, layout: dict, start_x: float, top: int, height: int, marker_top: int
    ) -> _RowGeometry:
        """复用命中区，局部重绘也必须能点击和框选整屏的字符及节奏点。"""
        placement = (start_x, top, height, marker_top)
        cached = self._row_geometries.get(idx)
        if cached and cached.layout is layout:
            if cached.placement == placement:
                return cached
            x, old_top, old_height, old_marker_top = cached.placement
            dy = top - old_top
            if x == start_x and height == old_height and marker_top - old_marker_top == dy:
                # 纯纵向滚动时横坐标、节奏点形状和宽度都没有改变。
                return _RowGeometry(
                    layout, placement, cached.char_xs,
                    [(r.translated(0, dy), i, j) for r, i, j in cached.char_hits],
                    [(r.translated(0, dy), i, j, k) for r, i, j, k in cached.checkpoint_hits],
                    cached.markers,
                )

        row = _RowGeometry(layout, placement, [], [], [], [])
        marker_height = self._fm_checkpoint.height()
        x = start_x
        for ci, ch in enumerate(self._project.sentences[idx].characters):
            width = layout["char_widths"][ci]
            end_width = layout["end_sentence_w"].get(ci, 0)
            row.char_xs.append(x)
            row.char_hits.append((QRect(int(x), top, int(width), height), idx, ci))
            markers = []
            mx = x
            for cp in range(ch.check_count):
                timed = cp < len(ch.global_timestamps)
                symbol = self._checkpoint_symbol(cp, timed)
                mw = self._marker_widths[symbol]
                markers.append((int(mx), symbol, timed))
                rect = QRect(int(mx), marker_top, mw, marker_height)
                row.checkpoint_hits.append((rect, idx, ci, cp))
                mx += mw
            if ch.is_sentence_end:
                # 停顿点在字右边，整个扩展区都可点击。
                timed = ch.global_sentence_end_ts is not None
                key = "cp_sentence_end_timed" if timed else "cp_sentence_end_empty"
                mx = int(x + width)
                markers.append((mx, self._checkpoint_markers[key], timed))
                rect = QRect(mx, top, end_width, height)
                row.checkpoint_hits.append((rect, idx, ci, ch.check_count))
            row.markers.append(markers)
            # 保留连词均分后的亚像素字距，避免长行累积取整误差。
            x += width + end_width
        return row

    # ---- 绘制 ----

    def _reference_layout(self, track, idx):
        return self._get_sentence_render_data(
            idx, track.sentences[idx], self._fm_reference, "ref", reference=track
        )

    def _reference_positions(self, idx, top, bottom):
        """从编辑轴向两侧排。缺行、无注音时不保留空槽，命中区不覆盖编辑轴。"""
        split = self._references_before_edit()
        refs = self._reference_tracks
        fm = self._fm_reference
        for above, tracks in ((True, reversed(refs[:split])), (False, refs[split:])):
            for track in tracks:
                if idx >= len(track.sentences) or not track.sentences[idx].characters:
                    continue
                layout = self._reference_layout(track, idx)
                ink_top = math.floor(layout["line_ink_top"])
                ink_bottom = math.ceil(layout["line_ink_bottom"]) + 1
                if self._reference_ruby and (layout["char_ruby_ink"] or layout["group_ruby_ink"]):
                    ruby_top = -fm.ascent() - 2 + layout["ruby_frame_top_off"]
                    ink_top = min(ink_top, math.floor(ruby_top))
                height = max(fm.height(), ink_bottom - ink_top + 2)
                if above:
                    base = top - 2 - ink_bottom
                    top -= height
                    hit_top = top
                else:
                    base = bottom + 2 - ink_top
                    hit_top = bottom
                    bottom += height
                yield track, layout, base, hit_top, height

    def _reference_geometry(
        self, track, idx, layout, left, right, top, height
    ) -> _ReferenceGeometry:
        x = self._line_start_x(int(layout["total_text_width"]), left, right)
        x += self._horizontal_shift()
        placement = (x, left, right, top, height)
        cached = self._reference_geometries.get((idx, track.id))
        if cached and cached.layout is layout:
            if cached.placement == placement:
                return cached
            if cached.placement[:3] == placement[:3] and cached.placement[4] == height:
                dy = top - cached.placement[3]
                return _ReferenceGeometry(
                    layout, placement,
                    [(r.translated(0, dy), tid, i, j) for r, tid, i, j in cached.hits],
                    cached.glyphs,
                )

        geometry = _ReferenceGeometry(layout, placement, [], [])
        chars = track.sentences[idx].characters
        widths = layout["char_widths"]
        for i, width in enumerate(widths):
            cell_x = x
            x += width
            if cell_x > right:
                break
            if x < left and i not in layout["linked_leader_groups"]:
                continue
            hit = QRect(round(cell_x), top, max(1, round(width)), height)
            geometry.hits.append((hit, track.id, idx, i))
            draw_x = round(cell_x + (width - layout["char_advances"][i]) / 2)
            annotation = None
            if self._reference_ruby and i not in layout["linked_non_leader"]:
                indices = layout["linked_leader_groups"].get(i, (i,))
                ruby = "".join(chars[j].ruby.text for j in indices if chars[j].ruby)
                if ruby:
                    rx = cell_x + (sum(widths[j] for j in indices) - self._ruby_advance(ruby)) / 2
                    annotation = (round(rx), ruby)
            geometry.glyphs.append((i, draw_x, annotation))
        return geometry

    def _paint_references(
        self, painter, idx, top, bottom, current_time, colors, base_color, region, frame_refs
    ):
        fm = self._fm_reference
        left, right = self._text_area_bounds()
        painting = False
        for track, layout, base, hit_top, ref_height in self._reference_positions(idx, top, bottom):
            geometry = self._reference_geometry(track, idx, layout, left, right, hit_top, ref_height)
            frame_refs[idx, track.id] = geometry
            self._reference_hits.extend(geometry.hits)
            if layout["wipe_span"] is not None:
                self._reference_wipes.setdefault(idx, []).append(layout["wipe_span"])
            # 完整保留可点击范围和下一帧走字依赖，只绘制脏区内的参考行。
            # hit_top/height 已含注音和 IPA 墨水边界，额外留出抗锯齿余量。
            if not region.intersects(QRect(left, hit_top - 4, right - left, ref_height + 8)):
                continue
            if not painting:
                painter.save()
                painter.setClipRect(QRect(left, 0, max(0, right - left), self.height()),
                                    Qt.ClipOperation.IntersectClip)
                painter.setFont(self._font_reference)
                painting = True
            row = track.sentences[idx]
            ink_top = base + layout["line_ink_top"]
            ink_bottom = base + layout["line_ink_bottom"] + 1
            for i, draw_x, annotation in geometry.glyphs:
                ch = row.characters[i]
                painter.setPen(base_color)
                if annotation:
                    rx, ruby = annotation
                    painter.setFont(self._font_ruby)
                    painter.drawText(rx, base - fm.ascent() - 2, ruby)
                    painter.setFont(self._font_reference)
                ratio = _char_wipe_ratio(layout, i, current_time)
                if ratio <= 0:
                    painter.drawText(draw_x, base, ch.char)
                    continue
                sid = ch.singer_id or row.singer_id
                if sid not in colors:
                    owner = self._project.get_singer(sid) or self._project.get_default_singer()
                    colors[sid] = [QColor(c) for c in owner.get_all_colors()]
                _draw_wipe(
                    painter, ratio, draw_x + layout["char_ink_offsets"][i],
                    layout["char_ink_widths"][i],
                    partial(painter.drawText, draw_x, base, ch.char),
                    partial(
                        _draw_split_text, painter, draw_x, base, ch.char,
                        colors[sid], int(ink_top), int(ink_bottom),
                    ),
                    snap=round,
                )
        if painting:
            painter.restore()

    @log_slow_method(
        "preview.paint",
        20,
        lambda self, args, kwargs: {
            "time_ms": self._current_time_ms,
            "playing": self._is_playing,
            "line": self._current_line_idx,
            "auto_line": self._last_auto_scroll_line_idx,
            "visible": self._visible_lines,
            "cache": len(self._sentence_cache),
        },
    )
    def paintEvent(self, a0: Optional[QPaintEvent]):
        if self._horizontal_layout_dirty:
            self._update_horizontal_scrollbar_range()
        elif self._viewport_calc_center != self._scroll_target_line:
            # 滚动中心变化：防抖，停稳后重算范围 + 预热新可视窗口
            self._viewport_settle_timer.start()

        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        # 填充背景
        painter.fillRect(self.rect(), theme.karaoke_bg)

        # 清空 hitbox 缓存
        self._checkpoint_hitboxes = []
        self._char_hitboxes = []
        self._singer_label_hits.clear()
        self._reference_hits = []
        self._reference_wipes = {}

        # 渲染时间：播放中主动拉取基于 perf_counter 外推的高精度时间，
        # 消除 QTimer 间隔 + Qt paint 调度带来的 ~16ms 抖动。
        if self._is_playing and self._audio_engine is not None:
            display_getter = getattr(self._audio_engine, "get_display_position_ms", None)
            current_time = (
                int(display_getter())
                if callable(display_getter)
                else self._audio_engine.get_position_ms()
            )
            self._current_time_ms = current_time
        else:
            current_time = self._current_time_ms

        total = self._preview_rows()
        if not total:
            self._row_geometries.clear()
            self._reference_geometries.clear()
            if len(getattr(self._project, "tracks", ())) > 1:
                painter.end()
                return
            painter.setPen(theme.text_hint)
            painter.drawText(
                self.rect(), Qt.AlignmentFlag.AlignCenter,
                self.tr("请拖入sug项目或者歌词文件或{paste}粘贴剪贴板上的歌词文件").format(
                    paste=format_key_for_display("Ctrl+V")
                )
            )
            painter.end()
            return

        w, h = self.width(), self.height()
        line_height = self._row_pitch()
        center_y = self._row_origin()
        sentences = self._project.sentences
        text_area_left, text_area_right = self._text_area_bounds()
        label_width = text_area_left - self._text_origin
        label_right = self._line_number_margin + label_width
        mixed_text = self.tr("混合") if label_width else ""
        horizontal_shift = self._horizontal_shift()

        font_current = self._font_current
        font_context = self._font_context
        font_ruby = self._font_ruby

        fm_current = self._fm_current
        fm_context = self._fm_context
        fm_ruby = self._fm_ruby
        fm_checkpoint = self._fm_checkpoint
        label_pad = singer_label_padding(self._fm_line_number) if label_width else 0
        number_ascent = self._fm_line_number.ascent() + label_pad
        number_descent = self._fm_line_number.descent() + label_pad

        default_highlight = theme.default_highlight
        default_singer = self._project.get_default_singer()
        singer_colors: dict[str, list[QColor]] = {}
        frame_rows: dict[int, _RowGeometry] = {}
        frame_refs: dict[tuple[int, str], _ReferenceGeometry] = {}
        clip = a0.rect() if a0 is not None else self.rect()
        region = a0.region() if a0 is not None else QRegion(clip)
        overhang = 4 + max(
            fm_current.height(), fm_context.height(), fm_ruby.height(),
            self._fm_needs_guide.horizontalAdvance(self._needs_guide_symbol),
            *self._marker_widths.values(),
        )

        # 计算可见行范围（留 1 行余量避免边缘裁切）
        half_visible = self._visible_lines / 2.0 + 1
        first_visible = max(0, int(self._scroll_center_line - half_visible))
        last_visible = min(total - 1, int(self._scroll_center_line + half_visible))

        # 播放+自动滚动时，用播放行做视觉高亮，不污染编辑光标
        effective_current = self._effective_current_line()

        _norm_sel = self.get_normalized_selection() if self._focus_char_idx >= 0 else None
        _ext_sel_set: Optional[set[tuple[int, int]]] = None
        if self._ext_selection_chars is not None:
            _ext_sel_set = set(self._ext_selection_chars)
            if self._ctrl_sel_active:
                _ext_sel_set |= self._ctrl_pending_chars()
        elif self._ctrl_sel_active:
            # Ctrl 拖拽期间仍显示原有单段选区，松开时才并入扩展选区
            _ext_sel_set = self._ctrl_pending_chars()
            _legacy_sel = self._legacy_normalized_selection()
            if _legacy_sel is not None:
                _ext_sel_set |= set(self._iter_range_chars(*_legacy_sel))
        _draw_focus_selection = bool(_ext_sel_set) or (
            _norm_sel is not None
            and (_norm_sel[0] != _norm_sel[2] or _norm_sel[1] != _norm_sel[3])
        )

        # 隐藏高亮时仍保留跨字符选区。
        show_selection = not self._hide_hitbox_highlights or _draw_focus_selection

        # 先取整再平移，避免奇数高度时 round(x.5) 随奇偶上下跳动。
        baseline = round(center_y)
        if self._reference_tracks:
            edit_origin = center_y + self._editing_offset()
            baseline = round(
                edit_origin - self._editing_height() / 2
                + max(fm_current.ascent(), fm_context.ascent())
                + self._ruby_spacing + fm_ruby.height()
            )

        for idx in range(first_visible, last_visible + 1):
            offset_y = self._row_offset_px(idx, line_height)
            if not -line_height <= center_y + offset_y <= h + line_height:
                continue
            y_center = baseline + offset_y

            is_current = idx == effective_current
            if is_current:
                base_color = theme.karaoke_text_current
            elif idx < effective_current:
                base_color = theme.karaoke_text_past
            else:
                base_color = theme.karaoke_text_future
            if self._reference_tracks:
                edit_center = round(edit_origin) + offset_y
                if idx >= len(sentences):
                    half = math.ceil(self.empty_edit_height() / 2)
                    self._paint_references(
                        painter, idx, edit_center - half, edit_center + half,
                        current_time, singer_colors, base_color, region, frame_refs,
                    )
                    continue
            line = sentences[idx]

            main_font = font_current if is_current else font_context
            main_fm = fm_current if is_current else fm_context

            # 使用缓存的渲染数据（字符宽度/分组/wipe时间/连词信息）
            _rd = self._get_sentence_render_data(
                idx, line, main_fm, "cur" if is_current else "ctx"
            )
            char_widths = _rd["char_widths"]
            _char_ink_offsets = _rd["char_ink_offsets"]
            _char_ink_widths = _rd["char_ink_widths"]
            char_advances = _rd["char_advances"]
            _char_uses_ipa = _rd.get("char_uses_ipa")
            _end_sentence_w = _rd["end_sentence_w"]
            total_text_width = _rd["total_text_width"]
            char_wipe_times = _rd["char_wipe_times"]
            _linked_leader_groups = _rd["linked_leader_groups"]
            _linked_non_leader = _rd["linked_non_leader"]
            _char_part_anchors = _rd["char_part_anchors"]
            _char_ruby_ink = _rd["char_ruby_ink"]
            _group_ruby_ink = _rd["group_ruby_ink"]
            # 连词框纵向几何（全行统一，见 _get_sentence_render_data）
            _frame_top_off = _rd.get("ruby_frame_top_off", -fm_ruby.ascent() - 1)
            _frame_bottom_off = _rd.get(
                "ruby_frame_bottom_off", fm_ruby.height() - fm_ruby.ascent() + 1
            )
            _char_ruby_timed_spans = _rd["char_ruby_timed_spans"]
            _group_ruby_timed_spans = _rd["group_ruby_timed_spans"]
            _group_ruby_wipe = _rd["group_ruby_wipe"]

            # 根据对齐方式计算起始 x 坐标
            start_x = self._line_start_x(
                total_text_width, text_area_left, text_area_right
            )
            start_x += horizontal_shift

            # 本行所有非空白字符的实际墨水上下边界（缓存于 entry：普通文本
            # 用 tightBoundingRect 像素口径，IPA/多码点簇用矢量轮廓含上下
            # 附加符；无字形码点的空矩形哨兵已剔除，零 advance 孤立附加符
            # 由矢量墨水兜底计入，避免 0 宽格子）。
            # 用于分色渲染时统一色带分界线，使同行各字符的分色视觉位置一致。
            _line_ink_top = int(y_center + _rd["line_ink_top"])
            _line_ink_bottom = int(y_center + _rd["line_ink_bottom"]) + 1

            # 高亮/选中/hitbox 矩形几何：覆盖从主文字 ink 顶到最大 marker ink 底，
            # per-line 统一。
            # - 顶端在主文字上方留 2px。
            # - 底端用 fm_checkpoint.height() 作为 marker 包络（而非 tightBoundingRect
            #   高度），抗 hinting/AA 边缘像素，避免 rect 切到 ▯/▮ 顶端外缘。
            _LINE_RECT_PAD = 2
            _marker_extent_h = fm_checkpoint.height()
            _line_marker_ink_bottom = _line_ink_bottom + self._cp_spacing + _marker_extent_h
            _rect_top = _line_ink_top - _LINE_RECT_PAD
            _rect_bottom = _line_marker_ink_bottom + _LINE_RECT_PAD
            _rect_height = max(1, _rect_bottom - _rect_top)
            # 行高 clamp（极紧凑布局时不溢出本行）
            if _rect_height > int(line_height):
                _rect_height = int(line_height)
                _rect_top = round(center_y - _rect_height / 2) + offset_y

            # 先画整行背景，避免相邻字符的背景盖住越界的笔画或跨字的注音框。
            marker_top = _line_ink_bottom + self._cp_spacing
            marker_y = marker_top - self._marker_glyph_top
            row = self._row_geometry(idx, _rd, start_x, _rect_top, _rect_height, marker_top)
            frame_rows[idx] = row
            self._char_hitboxes.extend(row.char_hits)
            self._checkpoint_hitboxes.extend(row.checkpoint_hits)
            if label_width:
                # 只缓存归属。改名、改色和切换语言不需要重排，走字时不再逐帧扫描整行。
                if "label_singers" not in _rd:
                    _rd["label_singers"] = line_singers(self._project, line)
                owners = _rd["label_singers"]
                label_rect = QRect(
                    self._line_number_margin, y_center - number_ascent,
                    label_width, number_ascent + number_descent,
                )
                if owners:
                    self._singer_label_hits.append((label_rect, owners))

            # 保留行号、注音框、导唱符号、标记和选区的实际外沿。
            ruby_y = y_center - main_fm.ascent() - self._ruby_spacing
            if self._reference_tracks:
                # 上沿只有实际存在注音才让出注音框。下沿同时避开 marker 和点击热区。
                if line.characters:
                    ref_top = _rect_top
                    if _char_ruby_ink or _group_ruby_ink:
                        ref_top = min(ref_top, math.floor(ruby_y + _frame_top_off))
                    ref_bottom = max(_rect_bottom, marker_y + self._marker_glyph_bottom + 1)
                else:
                    half = math.ceil(self.empty_edit_height() / 2)
                    ref_top, ref_bottom = edit_center - half, edit_center + half
                self._paint_references(
                    painter, idx, ref_top, ref_bottom, current_time, singer_colors, base_color,
                    region, frame_refs,
                )
            top = min(_rect_top, _line_ink_top, ruby_y + _frame_top_off, y_center - number_ascent)
            bottom = max(
                _rect_top + _rect_height, _line_ink_bottom + 3,
                marker_y + self._marker_glyph_bottom, ruby_y + _frame_bottom_off,
                y_center - main_fm.ascent() + self._fm_needs_guide.height(),
                y_center + number_descent,
            )
            if not region.intersects(QRect(0, top - 4, w, bottom - top + 9)):
                continue

            painter.setFont(self._font_line_number)
            painter.setPen(theme.line_number_current if is_current else theme.line_number_normal)
            line_num_text = str(idx + 1)
            line_num_w = self._fm_line_number.horizontalAdvance(line_num_text)
            painter.drawText(int(self._line_number_margin - line_num_w - 5), y_center, line_num_text)
            if label_width:
                if owners and region.intersects(label_rect):
                    painter.setPen(theme.karaoke_text_current if is_current else theme.karaoke_text_future)
                    draw_singer_label(painter, label_rect, self._fm_line_number, owners, mixed_text)
                # 标签后的 5 px 间距允许首字注音框越界，横向滚动不能侵入标签列。
                painter.save()
                painter.setClipRect(
                    label_right, 0, text_area_right - label_right, h, Qt.ClipOperation.IntersectClip
                )

            # 粉色高亮、指示线和走字指引都跟随选中的节奏点，与哪一行放大无关。
            timing_char = self._timing_char_in_line(line)
            selected_range = range(0)
            if show_selection and _norm_sel is not None:
                start_line, start_char, end_line, end_char = _norm_sel
                if start_line <= idx <= end_line:
                    first = start_char if idx == start_line else 0
                    stop = end_char + 1 if idx == end_line else len(char_widths)
                    selected_range = range(first, stop)

            singer = self._project.get_singer(line.singer_id) if line.singer_id else None
            highlight_color = (
                QColor(singer.color) if singer and singer.color else default_highlight
            )

            # 打轴指引开启时，Ruby 使用主题纯黑/白；非当前行把原 past/future
            # 灰度换算成等效 alpha 上限，未打轴/已打轴再保持 30%/100% 比例。
            # 关闭时由 _draw_ruby_base 直接绘制原有 base_color。
            _ruby_foreground = theme.karaoke_text_current
            _ruby_max_alpha = _foreground_alpha_for_color(
                base_color, _ruby_foreground, theme.karaoke_bg
            )

            # 走字预览指引：仅在「设置开启 + 播放中 + 选中的节奏点所在行」时，对本行
            # 以该节奏点所在字为锚，计算"上一个/正在/下一个"字群的过渡不透明度。
            if (
                self._preview_guide_enabled
                and self._is_playing
                and timing_char >= 0
            ):
                guide_alpha = self._compute_guide_alpha(line.characters, timing_char)
            else:
                guide_alpha = {}

            # 横向裁剪保留字形越界的余量。连词组的注音和外框由首字绘制。
            xs = row.char_xs
            first = max(0, bisect_left(xs, clip.left() - overhang) - 1)
            while first in _linked_non_leader:
                first -= 1
            visible = range(first, bisect_right(xs, clip.right() + overhang))
            for char_pos in visible:
                char_rect = row.char_hits[char_pos][0]
                if char_pos == timing_char and not self._hide_hitbox_highlights:
                    painter.fillRect(char_rect.adjusted(-1, 0, 1, 0), theme.karaoke_highlight_bg)

                selected = (
                    (idx, char_pos) in _ext_sel_set
                    if _ext_sel_set is not None
                    else char_pos in selected_range
                )
                if show_selection and selected:
                    painter.fillRect(char_rect.adjusted(-1, 0, 1, 0), theme.karaoke_selection_bg)

            for char_pos in visible:
                curr_x = xs[char_pos]
                ch_obj = line.characters[char_pos]
                ch = ch_obj.char
                char_w = char_widths[char_pos]
                # 与行标签和参考轴一致，未单独分配的字符沿用行级演唱者。
                sid = ch_obj.singer_id or line.singer_id
                char_colors = singer_colors.get(sid)
                if char_colors is None:
                    owner = self._project.get_singer(sid)
                    if not owner or not owner.color:
                        owner = default_singer
                    char_colors = [QColor(c) for c in owner.get_all_colors()]
                    singer_colors[sid] = char_colors

                # 连词组的注音由首字合并绘制。
                _grp = _linked_leader_groups.get(char_pos)
                ruby_text = None
                if _grp:
                    parts = [r.text for i in _grp if (r := line.characters[i].ruby)]
                    if parts:
                        ruby_text = "".join(parts)
                elif ch_obj.ruby and char_pos not in _linked_non_leader:
                    ruby_text = ch_obj.ruby.text

                if ruby_text is not None:
                    if _grp:
                        span_width = sum(char_widths[i] for i in _grp)
                        ruby_ink = _group_ruby_ink
                        timed_spans = _group_ruby_timed_spans
                        segments = _group_ruby_wipe.get(char_pos)
                        ruby_ratio = (
                            _piecewise_wipe_ratio(segments, current_time)
                            if segments else
                            _linear_ruby_ratio(char_wipe_times, _grp[0], _grp[-1], current_time)
                        )
                    else:
                        span_width = char_w
                        ruby_ink = _char_ruby_ink
                        timed_spans = _char_ruby_timed_spans
                        anchors = _char_part_anchors.get(char_pos)
                        if anchors and ch_obj.ruby:
                            widths = [self._ruby_advance(part.text) for part in ch_obj.ruby.parts]
                            ruby_ratio = _anchor_part_ratio(anchors, current_time, widths)
                        else:
                            ruby_ratio = _linear_ruby_ratio(
                                char_wipe_times, char_pos, char_pos, current_time
                            )

                    ruby_text_w = self._ruby_advance(ruby_text)
                    ruby_x = curr_x + (span_width - ruby_text_w) // 2
                    ink_offset, _r_ink_w, ink_top, ink_bottom = ruby_ink.get(
                        char_pos, (0, ruby_text_w, -fm_ruby.ascent(), fm_ruby.descent())
                    )
                    _r_ink_x = ruby_x + ink_offset
                    painter.setFont(font_ruby)
                    _draw_wipe(
                        painter, ruby_ratio, _r_ink_x, _r_ink_w,
                        partial(
                            _draw_ruby_base, painter, int(ruby_x), ruby_y, ruby_text,
                            timed_spans.get(char_pos, []), fm_ruby, _ruby_foreground, _ruby_max_alpha,
                            guide_enabled=self._preview_guide_enabled,
                            fallback_color=base_color,
                        ),
                        partial(
                            _draw_split_text, painter, int(ruby_x), ruby_y, ruby_text,
                            char_colors, int(ruby_y + ink_top), int(ruby_y + ink_bottom) + 1,
                        ),
                    )

                    if _grp:
                        # 连词框：Ruby 拼接串实际总宽 vs 字符组墨水宽度取更宽者
                        # （历史方法1/方法2 逻辑，保留原口径）。方法2 的字符墨水
                        # 取**格子左缘 + 墨水偏移**、_cum 累计格子宽——格子宽已含
                        # 节奏点标记/ruby 的加宽，因此框跟随下方主文字格子（含
                        # 节奏点占用），不引入格子内居中修正（用户报告：加了居中
                        # 修正后框贴到字形边缘、不再覆盖 2人 的节奏点占用，是回归）。
                        # --- 方法1：Ruby 拼接串墨水边界 ---
                        # 比较基准沿用历史口径：**排版宽**（advance）而非墨水宽
                        # （原代码 _ruby_box_w = ruby_text_w；方法选择的行为不变）
                        _ruby_box_left = _r_ink_x
                        _ruby_box_right = _r_ink_x + _r_ink_w
                        _ruby_box_w = ruby_text_w
                        # --- 方法2：字符组墨水边界并集（格子口径，历史行为）---
                        _char_ink_left = float('inf')
                        _char_ink_right = float('-inf')
                        _cum = 0
                        for _gci in _grp:
                            _char_ink_x = curr_x + _cum + _char_ink_offsets[_gci]
                            _char_ink_left = min(_char_ink_left, _char_ink_x)
                            _char_ink_right = max(_char_ink_right, _char_ink_x + _char_ink_widths[_gci])
                            _cum += char_widths[_gci]
                        _char_box_w = _char_ink_right - _char_ink_left
                        if _ruby_box_w < _char_box_w:
                            _box_left = int(_char_ink_left)
                            _box_right = int(_char_ink_right)
                        else:
                            _box_left = int(_ruby_box_left)
                            _box_right = int(_ruby_box_right)
                        _frame_x = _box_left - 2
                        # 框纵向几何**全行统一**（渲染数据缓存）：默认字体盒
                        # （ruby_y - ascent - 1 / height + 2，历史行为，同行同高），
                        # 仅当本行任一注音墨水越出字体盒（IPA 叠加附加符/声调条）
                        # 时按行整体扩张。逐组各用各的墨水会让 そう / ふ|た / り
                        # 相邻框高低不一（用户报告的回归）。
                        _frame_y = int(ruby_y + _frame_top_off)
                        _frame_w = (_box_right - _box_left) + 4
                        _frame_h = int(_frame_bottom_off - _frame_top_off)
                        _frame_color = QColor(base_color)
                        _frame_color.setAlpha(120)
                        painter.save()
                        _fp = QPen(_frame_color, 1.0)
                        _fp.setStyle(Qt.PenStyle.SolidLine)
                        painter.setPen(_fp)
                        painter.setBrush(Qt.BrushStyle.NoBrush)
                        painter.drawRoundedRect(
                            _frame_x, _frame_y, _frame_w, _frame_h, 2, 2,
                        )
                        painter.restore()

                # 主文字 — 基于 checkpoint 的逐字 wipe
                painter.setFont(main_font)
                # 使用 per-char singer 颜色（List[QColor]，支持分色）

                # 字符在 char_w 宽度内居中（与 ruby 对齐）。多码点/矢量簇
                # 的轮廓可能比 advance 宽（如 keycap 1️⃣）：此时按墨水左缘
                # 对齐格子，避免居中后墨迹越过下一字符。
                _is_vector_char = bool(
                    _char_uses_ipa and _char_uses_ipa[char_pos]
                )
                char_text_w = char_advances[char_pos]
                if (
                    _is_vector_char
                    and _char_ink_widths[char_pos] > char_text_w
                ):
                    char_draw_x = curr_x - min(
                        0.0, _char_ink_offsets[char_pos]
                    )
                else:
                    char_draw_x = curr_x + (char_w - char_text_w) // 2

                wipe_ratio = _char_wipe_ratio(_rd, char_pos, current_time)
                draw_x = int(char_draw_x)
                if wipe_ratio >= 1.0:
                    _draw_split_text(
                        painter, draw_x, y_center, ch, char_colors, _line_ink_top, _line_ink_bottom,
                    )
                else:
                    # 打轴指引只改变未走字部分的颜色。
                    alpha = guide_alpha.get(char_pos)
                    if alpha is not None:
                        draw_base = partial(
                            _draw_split_text, painter, draw_x, y_center, ch,
                            _guide_colors(char_colors, alpha), _line_ink_top, _line_ink_bottom,
                        )
                    else:
                        painter.setPen(base_color)
                        draw_base = partial(painter.drawText, draw_x, y_center, ch)
                    if wipe_ratio > 0:
                        _draw_wipe(
                            painter, wipe_ratio, char_draw_x + _char_ink_offsets[char_pos],
                            _char_ink_widths[char_pos], draw_base,
                            partial(
                                _draw_split_text, painter, draw_x, y_center, ch,
                                char_colors, _line_ink_top, _line_ink_bottom,
                            ),
                        )
                    else:
                        draw_base()

                # 导唱待办标记：在字符本体左上角叠加半透明红色 ✚
                # 不参与 wipe / 不参与布局，仅做视觉提示；红色取主题 accent_warning + alpha=128
                _ng_ch = line.characters[char_pos]
                if _ng_ch.needs_guide:
                    painter.save()
                    painter.setFont(self._font_needs_guide)
                    _ng_color = QColor(theme.accent_warning)
                    _ng_color.setAlpha(160)
                    painter.setPen(_ng_color)
                    # 锚点：字符 ink 区左上角附近。横向贴 char_draw_x；纵向贴 main_fm.ascent() 顶部。
                    # baseline 算法：top = y_center - main_fm.ascent()，符号 baseline = top + ascent。
                    _ng_top = int(y_center) - main_fm.ascent()
                    _ng_baseline = _ng_top + self._fm_needs_guide.ascent()
                    # 轻微向左偏一点 advance 的一半，让符号坐在字符左上角而非完全压在字符里
                    _ng_w = self._fm_needs_guide.horizontalAdvance(self._needs_guide_symbol)
                    _ng_x = int(char_draw_x) - _ng_w // 3
                    painter.drawText(_ng_x, _ng_baseline, self._needs_guide_symbol)
                    painter.restore()

                # 当前打轴位置指示线：锚定到整行实际 ink 底部（_line_ink_bottom），
                # 与字符的 fm.descent() 解耦——所有字符共用同一 y，
                # 避免短字符（无 descender）下方留大块空白。
                # y 偏移随主字号 descent 比例缩放，但与 marker 视觉顶端保持至少
                # 2 px 间距（cp_spacing - 2），避免大字号下 AA 让指示线色彩
                # 渗入 marker 顶端 stroke（典型现象：▯/▮ 顶端横划被指示线高亮色淹没）。
                if char_pos == timing_char:
                    _esw = _end_sentence_w.get(char_pos, 0)
                    _ind_off_natural = max(2, main_fm.descent() // 3)
                    _ind_off = min(_ind_off_natural, max(2, self._cp_spacing - 2))
                    _ind_y = int(_line_ink_bottom + _ind_off)
                    painter.setPen(highlight_color)
                    painter.drawLine(
                        int(curr_x),
                        _ind_y,
                        int(curr_x + char_w + _esw),
                        _ind_y,
                    )

                # 颜色随光标和主题实时变化，轮廓、基线和命中区可复用。
                for cp, (mx, symbol, timed) in enumerate(row.markers[char_pos]):
                    if ch_obj.selected_checkpoint_idx == cp:
                        color = char_colors[0]
                    else:
                        color = base_color if timed else _ruby_foreground
                    painter.fillPath(self._marker_path(symbol, mx, marker_y), color)

            if label_width:
                painter.restore()

        self._row_geometries = frame_rows
        self._reference_geometries = frame_refs
