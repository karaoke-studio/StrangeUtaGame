"""打轴预览行号旁的演唱者名称和配色色点。"""

from __future__ import annotations

from PyQt6.QtCore import QRect, QRectF, Qt
from PyQt6.QtGui import QColor, QFontMetrics, QPainter, QPainterPath, QPen

from strange_uta_game.backend.domain import Project, Sentence, Singer

_DOT_SIZE = 14
_LEFT_PADDING = 5
_TEXT_OFFSET = _LEFT_PADDING + _DOT_SIZE + 6
_RIGHT_PADDING = 3


def singer_label_padding(fm: QFontMetrics) -> int:
    """上下等量留白，给圆点描边各留 1 px。"""
    return max(0, _DOT_SIZE // 2 + 1 - fm.height() // 2)


def line_singers(project: Project, line: Sentence) -> tuple[Singer, ...]:
    """按非空白字符首次出现的顺序去重。缺少逐字分配时沿用行级演唱者。"""
    ids = dict.fromkeys(
        ch.singer_id or line.singer_id for ch in line.characters if ch.char.strip()
    )
    singers = {}
    for sid in ids:
        singer = project.get_singer(sid) or project.get_default_singer()
        singers[singer.id] = singer
    return tuple(singers.values())


def _draw_swatch(painter: QPainter, rect: QRect, singers: tuple[Singer, ...]) -> None:
    """混合行取前两人，左右各半。每人自己的分色仍按上下排列。"""
    circle = QPainterPath()
    circle.addEllipse(QRectF(rect))
    painter.save()
    painter.setClipPath(circle, Qt.ClipOperation.IntersectClip)
    owners = singers[:2]
    width = rect.width() // len(owners)
    for i, singer in enumerate(owners):
        colors = singer.get_all_colors()
        for j, color in enumerate(colors):
            top = j * rect.height() // len(colors)
            bottom = (j + 1) * rect.height() // len(colors)
            painter.fillRect(
                rect.x() + i * width, rect.y() + top, width, bottom - top, QColor(color)
            )
    painter.restore()
    # 浅色主题下的白色、深色主题下的黑色也要有清晰的轮廓。
    border = painter.pen().color()
    border.setAlpha(75)
    painter.strokePath(circle, QPen(border, 1))


def draw_singer_label(
    painter: QPainter,
    rect: QRect,
    fm: QFontMetrics,
    singers: tuple[Singer, ...],
    mixed_text: str,
) -> None:
    """沿用行号的字体和基线。列宽包含色点、文字和右侧留白。"""
    if not singers or rect.width() < _LEFT_PADDING + _DOT_SIZE:
        return
    painter.save()
    painter.setClipRect(rect, Qt.ClipOperation.IntersectClip)
    dot_y = rect.y() + (rect.height() - _DOT_SIZE) // 2
    _draw_swatch(
        painter, QRect(rect.x() + _LEFT_PADDING, dot_y, _DOT_SIZE, _DOT_SIZE), singers
    )
    available = rect.width() - _TEXT_OFFSET - _RIGHT_PADDING
    if available > 0:
        name = mixed_text if len(singers) > 1 else singers[0].name
        text = fm.elidedText(name, Qt.TextElideMode.ElideRight, available)
        baseline = rect.y() + singer_label_padding(fm) + fm.ascent()
        painter.drawText(rect.x() + _TEXT_OFFSET, baseline, text)
    painter.restore()
