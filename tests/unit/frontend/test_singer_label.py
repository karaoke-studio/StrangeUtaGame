"""打轴预览的演唱者标签、固定列和实际绘制。"""

from __future__ import annotations

import pytest
from PyQt6.QtCore import QEvent, QPoint, QRect, Qt
from PyQt6.QtGui import QColor, QFontMetrics, QHelpEvent, QImage, QPainter
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QToolTip

from strange_uta_game.backend.domain import LyricTrack, Project, Sentence, Singer
from strange_uta_game.frontend.editor.timing.karaoke_preview import KaraokePreview
from strange_uta_game.frontend.editor.timing.singer_label import (
    draw_singer_label,
    line_singers,
)


def test_label_uses_visible_characters_in_order_and_falls_back_to_line():
    a = Singer(name="A", is_default=True)
    b = Singer(name="B")
    c = Singer(name="C")
    project = Project(singers=[a, b, c])
    line = Sentence.from_text("　歌 声", a.id)
    line.characters[1].singer_id = line.characters[3].singer_id = b.id
    assert line_singers(project, line) == (b,)
    line.characters[3].singer_id = ""
    assert line_singers(project, line) == (b, a)
    line.characters[0].char = "風"
    line.characters[0].singer_id = c.id
    assert line_singers(project, line) == (c, b, a)
    line.characters[1].singer_id = "missing"
    assert line_singers(project, line) == (c, a)
    assert line_singers(project, Sentence.from_text(" 　 ", a.id)) == ()


def test_swatch_preserves_split_colors_and_text_fits_in_pixels(qapp):
    class Recorder(QPainter):
        def drawText(self, x, y, text):  # noqa: N802
            self.text = text
            super().drawText(x, y, text)

    a = Singer(
        name="Long name " * 12,
        color="#FF0000",
        color_mode="split",
        split_colors=["#00FF00"],
    )
    b = Singer(name="B", color="#0000FF")
    image = QImage(280, 50, QImage.Format.Format_ARGB32_Premultiplied)
    rect = QRect(12, 10, 90, 30)
    painter = Recorder(image)
    try:
        fm = QFontMetrics(painter.font())
        draw_singer_label(painter, rect, fm, (a,), "混合")
        assert painter.text and painter.text != a.name
        assert fm.horizontalAdvance(painter.text) < rect.width()
        a.rename("A")
        draw_singer_label(painter, rect, fm, (a,), "混合")
        assert painter.text == "A"
        draw_singer_label(painter, rect, fm, (a, b, Singer(name="C")), "混合")
        assert painter.text == "混合"
    finally:
        painter.end()
    assert image.pixelColor(21, 22) == QColor("#FF0000")
    assert image.pixelColor(21, 28) == QColor("#00FF00")
    assert image.pixelColor(27, 25) == QColor("#0000FF")


def test_unassigned_characters_use_the_same_line_colors_as_the_labels(
    qtbot, monkeypatch
):
    from strange_uta_game.frontend.editor.timing import karaoke_preview as renderer

    project = Project(
        singers=[
            Singer(name="A", color="#770011", is_default=True),
            Singer(name="B", color="#008844"),
        ]
    )
    for i, singer in enumerate(project.singers):
        line = Sentence.from_text("音", singer.id)
        char = line.characters[0]
        char.singer_id = ""
        char.add_timestamp(10 + i * 100)
        char.set_sentence_end_ts(50 + i * 100)
        project.sentences.append(line)
    view = KaraokePreview()
    qtbot.addWidget(view)
    view.set_project(project)
    view.set_current_time_ms(1200)
    colors = []
    monkeypatch.setattr(
        renderer,
        "_draw_split_text",
        lambda painter, x, y, ch, inks, top, bottom: colors.append(inks[0].name()),
    )
    view.grab()
    assert (
        colors
        == [singers[0].color for _, singers in view._singer_label_hits]
        == [
            "#770011",
            "#008844",
        ]
    )


@pytest.mark.parametrize("alignment", ["left", "center", "right"])
def test_label_stays_fixed_while_both_tracks_scroll(qtbot, alignment):
    singer = Singer(name="七海", is_default=True)
    other = Singer(name="空", color="#029BD1")
    lines = [
        Sentence.from_text("長" * 45, singer.id),
        Sentence.from_text("行" * 90, other.id),
    ]
    project = Project(
        singers=[singer, other],
        tracks=[
            LyricTrack(sentences=[lines[0]]),
            LyricTrack(sentences=[lines[1]]),
        ],
    )
    view = KaraokePreview()
    qtbot.addWidget(view)
    view.resize(520, 410)
    view.set_alignment(alignment)
    view.set_alignment_margin(0)
    view.set_singer_labels(True, 96)
    view.show()
    view.set_project(project)
    bar = view._horizontal_scrollbar
    assert bar.maximum() > 0
    bar.setValue(0)
    view.grab()
    label_rect, singers = view._singer_label_hits[0]
    assert singers == (singer,) and label_rect.width() == 96
    assert view._char_hitboxes[0][0].left() > label_rect.right()
    before = view.grab(label_rect).toImage()
    bar.setValue(bar.maximum() // 2)
    assert view.grab(label_rect).toImage() == before
    assert view._reference_hits
    bar.setValue(bar.maximum())
    assert view.grab(label_rect).toImage() == before
    assert view._char_hitboxes[0][0].left() < label_rect.x()
    clicked = []
    view.char_selected.connect(lambda *args: clicked.append(args))
    view.seek_to_char_requested.connect(lambda *args: clicked.append(args))
    QTest.mouseClick(view, Qt.MouseButton.LeftButton, pos=label_rect.center())
    QTest.mouseDClick(view, Qt.MouseButton.LeftButton, pos=label_rect.center())
    assert not clicked


@pytest.mark.parametrize("alignment", ["left", "center", "right"])
def test_narrow_preview_keeps_lyrics_visible_with_wide_label_and_margin(
    qtbot, alignment
):
    project = Project()
    project.sentences = [Sentence.from_text("小さな窓", project.singers[0].id)]
    view = KaraokePreview()
    qtbot.addWidget(view)
    view.resize(344, 400)
    view.set_alignment(alignment)
    view.set_alignment_margin(500)
    view.set_singer_labels(True, 320)
    view.set_project(project)
    view.show()
    view.grab()
    label = view._singer_label_hits[0][0]
    left, right = view._text_area_bounds()
    assert 0 < label.width() < 320
    assert any(x.right() >= left and x.left() < right for x, *_ in view._char_hitboxes)


def test_label_uses_existing_margin_and_hover_lists_all_singers(qtbot, monkeypatch):
    project = Project()
    a = project.get_default_singer()
    b, c = Singer(name="B"), Singer(name="C")
    project.singers.extend([b, c])
    line = Sentence.from_text("朝昼夜", a.id)
    project.sentences = [line]
    view = KaraokePreview()
    qtbot.addWidget(view)
    view.resize(800, 450)
    view.set_alignment("left")
    view.set_alignment_margin(168)
    view.set_project(project)
    view.set_singer_labels(False, 112)
    view.grab()
    assert not view._singer_label_hits
    start = view._char_hitboxes[0][0].x()
    view.set_singer_labels(True, 112)
    view.grab()
    assert view._char_hitboxes[0][0].x() == start
    box = view._singer_label_hits[0][0]
    before = view.grab(box).toImage()
    a.rename("New name")
    a.change_color("#30D487")
    view.request_repaint()
    assert view.grab(box).toImage() != before
    layout = view._row_geometries[0].layout
    line.characters[1].singer_id = b.id
    line.characters[2].singer_id = c.id
    view.refresh_singer_labels()
    view.grab()
    assert view._row_geometries[0].layout is layout
    assert view._singer_label_hits[0][1] == (a, b, c)
    shown = []
    monkeypatch.setattr(QToolTip, "showText", lambda pos, text, *_: shown.append(text))
    event = QHelpEvent(QEvent.Type.ToolTip, box.center(), QPoint(100, 100))
    QApplication.sendEvent(view, event)
    assert shown == ["New name\nB\nC"]
    view.set_singer_labels(True, 240)
    view.grab()
    assert view._char_hitboxes[0][0].x() == start + 240 - 168
    view.resize(300, 450)
    view.grab()
    assert view._singer_label_hits[0][0].width() < 240
    view.set_singer_labels(False, 240)
    view.grab()
    assert view._char_hitboxes[0][0].x() == start


def test_track_override_controls_label_column_without_changing_global_default(qtbot):
    project = Project()
    singer = project.get_default_singer()
    project.sentences = [Sentence.from_text("歌", singer.id)]
    project.tracks.append(
        LyricTrack(name="副轴", sentences=[Sentence.from_text("声", singer.id)])
    )
    view = KaraokePreview()
    qtbot.addWidget(view)
    view.resize(800, 450)
    view.set_alignment("left")
    view.set_alignment_margin(0)
    view.set_singer_labels(True, 112)
    view.set_project(project)
    view.show()
    view.grab()
    shown_x = view._char_hitboxes[0][0].x()
    assert view._singer_label_hits and shown_x > view._text_origin + 100

    project.active_track.show_singer_labels = False
    view.refresh_singer_labels()
    view.grab()
    hidden_x = view._char_hitboxes[0][0].x()
    assert not view._singer_label_hits and hidden_x == view._text_origin
    assert view._show_singer_labels  # 软件默认未被轴选择改写

    project.active_track.show_singer_labels = True
    project.select_track(project.tracks[1].id)  # None：跟随软件默认
    view.set_project(project)
    view.grab()
    assert view._singer_label_hits and view._char_hitboxes[0][0].x() == shown_x

    # 全局默认关闭时，没有单独选择的轴隐藏；显式开启的轴仍显示。
    project.active_track.show_singer_labels = True
    project.select_track(project.tracks[0].id)
    project.tracks[1].show_singer_labels = None
    view.set_singer_labels(False, 112)
    view.grab()
    assert view._singer_label_hits
    project.select_track(project.tracks[1].id)
    view.set_project(project)
    view.grab()
    assert not view._singer_label_hits
    assert view._char_hitboxes[0][0].x() == view._text_origin
    view.set_singer_labels(True, 112)
    view.grab()
    assert view._singer_label_hits and view._char_hitboxes[0][0].x() == shown_x
