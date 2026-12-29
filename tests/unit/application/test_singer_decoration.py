"""演唱者装饰的分段、节奏点及停顿点迁移。"""

from copy import deepcopy

import pytest

from strange_uta_game.backend.application.singer_decoration import (
    SingerDecoration,
    insert_singer_decoration,
)
from strange_uta_game.backend.domain import (
    Character,
    Project,
    Ruby,
    RubyPart,
    Sentence,
    Singer,
)
from strange_uta_game.backend.infrastructure.exporters.nicokara_exporter import (
    NicokaraExporter,
)
from strange_uta_game.backend.infrastructure.parsers.annotated_text import (
    sentence_to_timed_line,
)


def test_blank_offsets_only_insert_text_per_run_and_per_line():
    row = Sentence.from_text("甲乙丙丁戊", "a")
    row.characters[0].singer_id = ""  # 沿用行级演唱者
    row.characters[0].linked_to_next = True
    row.characters[1].add_timestamp(500)
    row.characters[2].singer_id = "b"
    row.characters[-1].add_timestamp(900)
    row.characters[-1].set_sentence_end_ts(1200)
    original = list(row.characters)
    whole = Sentence.from_text("己 庚", "a")
    other = Sentence.from_text("辛", "b")
    empty = Sentence(singer_id="a")
    space = Sentence(singer_id="a", characters=[Character(" ", check_count=0)])
    rows = [row, whole, other, empty, space]

    assert insert_singer_decoration(rows, SingerDecoration("a")) == 3
    assert [r.text for r in rows] == ["（甲乙）丙（丁戊）", "（己 庚）", "辛", "", " "]
    assert [c for c in row.characters if c.char not in "（）"] == original
    assert original[0].linked_to_next and original[1].timestamps == [500]
    assert original[-1].is_sentence_end and original[-1].all_timestamps == [900, 1200]
    for line in (row, whole):
        assert [c.is_line_end for c in line.characters] == [False] * (
            len(line.text) - 1
        ) + [True]
        for ch in line.characters:
            if ch.char in "（）":
                assert ch.singer_id == "a"
                assert ch.total_timing_points == 0 and not ch.all_timestamps


def test_multicharacter_decoration_uses_original_times_and_moves_only_tail_pause():
    row = Sentence.from_text("甲乙丙", "a")
    first, middle, last = row.characters
    first.check_count = 0
    middle.add_timestamp(550)
    middle.is_sentence_end = True
    middle.set_sentence_end_ts(610)
    last.check_count = 2
    last.add_timestamp(700)
    last.add_timestamp(800)
    last.set_sentence_end_ts(1000)
    last.set_ruby(Ruby(parts=[RubyPart("a"), RubyPart("b")]))
    last.set_offset(-20)
    options = SingerDecoration("a", "👩‍🎤【", "】⭐️", advance_ms=50, delay_ms=125)

    assert insert_singer_decoration([row], options) == 1
    assert row.chars == ["👩‍🎤", "【", "甲", "乙", "丙", "】", "⭐️"]
    pre, second, _, _, _, post, end = row.characters
    assert pre.check_count == 1 and pre.timestamps == [500]
    assert second.total_timing_points == 0
    assert middle.is_sentence_end and middle.all_timestamps == [550, 610]
    assert last.timestamps == [700, 800] and not last.is_sentence_end
    assert last.sentence_end_ts is None and last.global_sentence_end_ts is None
    assert last.ruby.timestamps == [700, 800]
    assert [part.offset_ms for part in last.ruby.parts] == [0, 100]
    assert post.timestamps == [1000] and post.check_count == 1
    assert not post.is_sentence_end
    assert end.check_count == 0 and end.is_sentence_end and end.is_line_end
    assert end.sentence_end_ts == 1125
    assert row.is_fully_timed()


def test_no_tail_pause_uses_last_regular_time_and_keeps_next_singer_unchanged():
    row = Sentence.from_text("甲乙丙", "a")
    first, last, other = row.characters
    first.add_timestamp(80)
    last.check_count = 2
    last.add_timestamp(250)
    last.add_timestamp(410)
    other.singer_id = "b"
    other.add_timestamp(900)
    other.set_sentence_end_ts(1100)
    before = deepcopy(other)
    options = SingerDecoration("a", advance_ms=120, delay_ms=70)

    assert insert_singer_decoration([row], options) == 1
    pre, _, _, post, _ = row.characters
    assert pre.timestamps == [0]
    assert not post.is_line_end and post.is_sentence_end
    assert post.check_count == 0 and post.timestamps == []
    assert post.sentence_end_ts == 480
    assert other == before


def test_no_time_never_borrows_from_neighboring_runs_or_new_prefix():
    row = Sentence.from_text("甲乙丙丁戊", "b")
    for i in (1, 3):
        row.characters[i].singer_id = "a"
    for i in (0, 2, 4):
        row.characters[i].add_timestamp(1000 * (i + 1))
    options = SingerDecoration("a", advance_ms=10, delay_ms=20)

    assert insert_singer_decoration([row], options) == 2
    assert row.text == "甲（乙）丙（丁）戊"
    for i in (1, 5):
        pre, _, post = row.characters[i : i + 3]
        assert pre.check_count == 1 and not pre.timestamps
        assert post.is_sentence_end and post.sentence_end_ts is None
        assert post.check_count == 0 and not post.timestamps
    assert row.characters[1] is not row.characters[5]


@pytest.mark.parametrize("old_end", [None, 0, 570])
def test_zero_delay_is_distinct_from_an_empty_time(old_end):
    row = Sentence.from_text("甲", "a")
    original = row.characters[0]
    original.add_timestamp(0)
    if old_end is not None:
        original.set_sentence_end_ts(old_end)

    insert_singer_decoration([row], SingerDecoration("a", delay_ms=0))
    pre, _, post = row.characters
    assert not pre.total_timing_points
    assert not original.is_sentence_end and original.timestamps == [0]
    assert post.check_count == int(old_end is not None)
    assert post.timestamps == ([] if old_end is None else [old_end])
    assert post.is_sentence_end and post.sentence_end_ts == (old_end or 0)


def test_prefix_only_keeps_existing_pause_and_suffix_only_sees_trailing_untimed_text():
    row = Sentence.from_text("字", "a")
    original = row.characters[0]
    original.set_sentence_end_ts(300)
    insert_singer_decoration([row], SingerDecoration("a", suffix="", advance_ms=0))
    assert row.text == "（字" and row.characters[0].timestamps == [300]
    assert original.is_sentence_end and original.is_line_end
    insert_singer_decoration([row], SingerDecoration("a", prefix="", suffix="！"))
    insert_singer_decoration([row], SingerDecoration("a", prefix="", delay_ms=25))
    assert row.text == "（字！）"
    assert original.sentence_end_ts is None and not original.is_sentence_end
    assert row.characters[-1].all_timestamps == [300, 325]


def test_missing_singer_or_both_sides_off_is_a_noop():
    row = Sentence.from_text("甲", "a")
    before = deepcopy(row)
    assert insert_singer_decoration([row], SingerDecoration("b")) == 0
    assert insert_singer_decoration([row], SingerDecoration("a", "", "", 10, 30)) == 0
    assert row == before


def test_forced_singer_tag_precedes_prefix_and_links_do_not_cross_insertions():
    row = Sentence.from_text("甲乙丙丁", "a")
    for ch in row.characters[1:3]:
        ch.singer_id = "b"
    row.characters[1].force_singer_tag = True
    for ch in row.characters[:-1]:
        ch.linked_to_next = True

    insert_singer_decoration([row], SingerDecoration("b"))
    assert [ch.char for ch in row.characters if ch.force_singer_tag] == ["（"]
    assert [ch.char for ch in row.characters if ch.linked_to_next] == ["乙"]
    line, _ = sentence_to_timed_line(
        row.characters,
        singer_id_to_name={"a": "主唱", "b": "和声"},
        line_singer_id="a",
        default_singer_id="a",
    )
    assert line.count("【和声】") == 1
    assert "【和声】（{乙丙" in line


@pytest.mark.parametrize("force_tag", [False, True])
def test_export_treats_decoration_and_lyrics_as_one_singer(tmp_path, force_tag):
    project = Project()
    lead = project.singers[0]
    harmony = Singer(name="和声")
    project.add_singer(harmony)
    row = Sentence.from_text("甲乙丙", lead.id)
    project.add_sentence(row)
    for i, ch in enumerate(row.characters, 1):
        ch.add_timestamp(1000 * i)
    row.characters[-1].set_sentence_end_ts(3500)
    row.characters[1].singer_id = harmony.id
    row.characters[1].force_singer_tag = force_tag
    insert_singer_decoration(
        project.sentences, SingerDecoration(harmony.id, advance_ms=100, delay_ms=200)
    )
    assert [ch.singer_id for ch in row.characters] == [lead.id] + [harmony.id] * 3 + [
        lead.id
    ]

    output = tmp_path / "harmony.lrc"
    NicokaraExporter().export(
        project,
        str(output),
        singer_ids={harmony.id},
        insert_singer_tags=True,
        singer_map={lead.id: "主唱", harmony.id: "和声"},
    )
    text = output.read_text(encoding="utf-8-sig")
    assert "【和声】[00:01:90]（[00:02:00]乙）[00:02:20]" in text
    assert text.count("【和声】") == 1
    assert "甲" not in text and "丙" not in text
