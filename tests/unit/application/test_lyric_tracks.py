"""多轴项目、跨轴命令、文件兼容和导出来源。"""

from copy import deepcopy
import json

import pytest

from strange_uta_game.backend.application import CommandManager
from strange_uta_game.backend.application.commands.sentence_snapshot import (
    SentenceSnapshotCommand,
)
from strange_uta_game.backend.application.commands.tracks import (
    TrackGroupsCommand,
    TrackLayoutCommand,
    TrackRowsCommand,
)
from strange_uta_game.backend.application.export_service import ExportService
from strange_uta_game.backend.application.lyric_tracks import (
    auto_groups,
    copy_groups,
    copy_line_times,
    derive_track,
    fill_template,
    import_tracks,
    row_times,
)
from strange_uta_game.backend.application.track_output import (
    combine_tracks,
    output_sources,
    track_plan,
)
from strange_uta_game.backend.domain import (
    AxisGroup,
    LyricTrack,
    Project,
    Ruby,
    RubyPart,
    Sentence,
    Singer,
)
from strange_uta_game.backend.infrastructure.parsers.romaji import RomajiOptions
from strange_uta_game.backend.infrastructure.persistence.sug_io import (
    SugParseError,
    SugProjectParser,
)


def line(text, sid="vocal", start=None, end=None):
    row = Sentence.from_text(text, sid)
    if start is not None:
        row.characters[0].add_timestamp(start)
    if end is not None:
        row.characters[-1].set_sentence_end_ts(end)
    return row


@pytest.fixture
def duet():
    project = Project()
    project.singers[0].name = "主歌"
    project.singers.extend(
        Singer(name=name, color="#116699") for name in ("和声1", "和声2")
    )
    project.active_track.name = "A"
    project.tracks.append(LyricTrack(name="B"))
    for i, track in enumerate(project.tracks):
        track.sentences = [
            line(text, singer.id, 10000 * i + j * 1000, 10000 * i + j * 1000 + 700)
            for j, (text, singer) in enumerate(
                zip(("甲乙丙", "天地人")[i], project.singers)
            )
        ]
    return project


def test_per_track_groups_and_stable_output_identity(duet, tmp_path):
    a, b = duet.tracks
    a.axis_groups = auto_groups(duet, a)
    b.axis_groups = copy_groups(a.axis_groups)
    duet.primary_track_id = b.id
    b.axis_groups[0].is_primary = False
    b.axis_groups[2].is_primary = True
    b.visible = False
    a.cursor = (2, 0, 0)
    plan = track_plan(duet)
    outputs = plan["outputs"]
    assert len(outputs) == len({out["group_id"] for out in outputs}) == 6
    assert [out["name"] for out in outputs] == [
        "B_和声2",
        "A_主歌",
        "A_和声1",
        "A_和声2",
        "B_主歌",
        "B_和声1",
    ]
    assert [out["is_primary"] for out in outputs] == [True] + [False] * 5
    path = tmp_path / "duet.sug"
    SugProjectParser.save(duet, str(path))
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    assert "sentences" not in data and "axis_groups" not in data
    assert data["version"] == "0.4.0"
    restored = SugProjectParser.load(str(path))
    assert track_plan(restored) == plan
    assert restored.active_track.cursor == (2, 0, 0)
    assert not restored.track_by_id(b.id).visible
    assert restored.primary_track_id == b.id
    assert row_times(restored.tracks[1].sentences[0]) == (10000, 10700)
    restored.tracks.reverse()
    restored.tracks[0].name = "翻译"
    assert track_plan(restored)["outputs"][0]["group_id"] == b.axis_groups[2].id
    restored.tracks[0].axis_groups.clear()
    assert len(output_sources(restored)) == 4
    restored.tracks[1].axis_groups.clear()
    assert len(output_sources(restored)) == 2
    assert all(out["group_id"] is None for out in track_plan(restored)["outputs"])


def test_single_track_legacy_migration_and_reopen(duet, tmp_path):
    duet.tracks.pop()
    duet.axis_groups = auto_groups(duet, duet.active_track)
    data = SugProjectParser.serialize(duet)
    assert "tracks" not in data and len(data["sentences"]) == 3
    data.pop("track_id")
    data.pop("track_name")
    data.pop("editor_state")
    for group in data["axis_groups"]:
        group.pop("id")
    path = tmp_path / "legacy.sug"
    path.write_text(json.dumps(data), encoding="utf-8")
    old = SugProjectParser.load(str(path))
    assert old.active_track.name == "主轴"
    assert track_plan(old) == track_plan(SugProjectParser.load(str(path)))
    old.active_track.name = "歌"
    old.active_track.cursor = (1, 0, 0)
    new = SugProjectParser._dict_to_project(SugProjectParser.serialize(old))
    assert new.active_track.name == "歌"
    assert new.active_track.cursor == (1, 0, 0)
    assert track_plan(new) == track_plan(old)


def test_per_track_singer_label_choice_is_optional_and_roundtrips(duet, tmp_path):
    a, b = duet.tracks
    assert a.show_singer_labels is None and b.show_singer_labels is None
    data = SugProjectParser.serialize(duet)
    assert all("show_singer_labels" not in track for track in data["tracks"])

    a.show_singer_labels = False
    b.show_singer_labels = True
    path = tmp_path / "labels.sug"
    SugProjectParser.save(duet, str(path))
    raw = json.loads(path.read_text(encoding="utf-8-sig"))
    assert [track["show_singer_labels"] for track in raw["tracks"]] == [False, True]
    restored = SugProjectParser.load(str(path))
    assert [track.show_singer_labels for track in restored.tracks] == [False, True]

    # 单轴文件沿用顶层歌词结构，选择同样随轴保存。
    single = Project()
    single.active_track.show_singer_labels = False
    single_path = tmp_path / "single.sug"
    SugProjectParser.save(single, str(single_path))
    raw = json.loads(single_path.read_text(encoding="utf-8-sig"))
    assert "tracks" not in raw and raw["show_singer_labels"] is False
    assert SugProjectParser.load(str(single_path)).active_track.show_singer_labels is False


def test_invalid_track_singer_label_choice_falls_back_to_software_default(duet):
    data = SugProjectParser.serialize(duet)
    data["tracks"][0]["show_singer_labels"] = "no"
    restored = SugProjectParser._dict_to_project(data)
    assert restored.tracks[0].show_singer_labels is None


@pytest.mark.parametrize(
    "corruption", ["missing", "empty", "duplicate", "duplicate_group"]
)
def test_invalid_track_structure_is_not_silently_collapsed(duet, tmp_path, corruption):
    duet.axis_groups = auto_groups(duet, duet.active_track)
    data = SugProjectParser.serialize(duet)
    a, b = data["tracks"]
    if corruption == "empty":
        data["tracks"] = []
    elif corruption == "duplicate":
        b["id"] = a["id"]
    elif corruption == "duplicate_group":
        a["axis_groups"][0]["id"] = a["axis_groups"][1]["id"]
    else:
        del a["id"]
    path = tmp_path / "bad.sug"
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(SugParseError):
        SugProjectParser.load(str(path))


def test_history_undo_redo_after_focus_and_layout_changes(duet):
    a, b = duet.tracks
    history = CommandManager()
    history.bind_project(duet)
    history.execute(
        SentenceSnapshotCommand(duet, deepcopy(a.sentences), [line("先")], "edit A")
    )
    duet.select_track(b.id)
    history.execute(
        SentenceSnapshotCommand(duet, deepcopy(b.sentences), [line("后")], "edit B")
    )
    history.execute(TrackLayoutCommand(duet, "delete A", tracks=[b]))
    assert history.undo() == "delete A"
    duet.select_track(a.id)
    assert history.undo() == "edit B"
    assert duet.active_track is b and b.sentences[0].text == "天"
    assert a.sentences[0].text == "先"
    assert history.undo() == "edit A"
    assert duet.active_track is a and a.sentences[0].text == "甲"
    assert [history.redo() for _ in range(3)] == ["edit A", "edit B", "delete A"]
    assert duet.tracks == [b] and b.sentences[0].text == "后"
    assert duet.primary_track_id == b.id


def test_groups_and_multi_row_commands_are_atomic(duet):
    a, b = duet.tracks
    history = CommandManager()
    history.bind_project(duet)
    groups = {t.id: auto_groups(duet, t) for t in duet.tracks}
    history.execute(TrackGroupsCommand(duet, "groups", groups, b.id))
    before = {t.id: deepcopy(t.sentences) for t in duet.tracks}
    for t in duet.tracks:
        t.sentences.pop()
    history.execute(TrackRowsCommand(duet, "rows", before))
    history.undo()
    assert [len(t.sentences) for t in duet.tracks] == [3, 3]
    history.undo()
    assert duet.primary_track_id == a.id and not a.axis_groups and not b.axis_groups
    history.redo()
    assert duet.primary_track_id == b.id and a.axis_groups != []
    history.redo()
    assert [len(t.sentences) for t in duet.tracks] == [2, 2]


def test_copy_line_times_uses_indices_and_preserves_character_timing():
    source = LyricTrack(
        sentences=[
            line("あ", start=0, end=800),
            line("い", start=1200, end=1700),
            line("う", start=3300),
        ]
    )
    target = LyricTrack(sentences=[line("天空", start=200), line("海洋", start=400)])
    target.sentences[0].characters[1].add_timestamp(500)
    target.sentences[1].characters[1].add_timestamp(900)
    missing = copy_line_times(source, target)
    assert (missing.changed, missing.unmatched) == (2, 1)
    assert row_times(missing.sentences[0]) == (200, 800)
    assert row_times(missing.sentences[1]) == (400, 1700)
    rewrite = copy_line_times(source, target, mode="overwrite")
    assert (rewrite.changed, rewrite.conflicts) == (1, [2])
    assert row_times(rewrite.sentences[0]) == (0, 800)
    assert rewrite.sentences[0].characters[1].timestamps == [500]
    assert rewrite.sentences[1] == target.sentences[1]
    clear = copy_line_times(source, target, mode="clear", first=1, last=1)
    assert (clear.changed, clear.unmatched, clear.conflicts) == (1, 0, [])
    assert row_times(clear.sentences[1]) == (1200, 1700)
    assert clear.sentences[1].characters[1].timestamps == []
    assert row_times(target.sentences[0]) == (200, None)


def test_blank_template_persists_and_only_supplies_missing_times(duet):
    original = duet.tracks[0]
    template = derive_track(original, "翻译", "times")
    duet.tracks.append(template)
    saved = SugProjectParser._dict_to_project(SugProjectParser.serialize(duet))
    rows = saved.tracks[-1].sentences
    assert len(rows) == 3 and all(not row.characters for row in rows)
    assert row_times(rows[0]) == (0, 700)
    pasted = [line("风"), line("月", start=1010), line("雪", end=2550)]
    fill_template(rows, pasted)
    assert [row_times(r) for r in pasted] == [(0, 700), (1010, 1700), (2000, 2550)]
    assert [r.text for r in original.sentences] == list("甲乙丙")
    assert all(
        row_times(r) == (None, None)
        for r in derive_track(original, "副本", "untimed").sentences
    )


def test_duplicate_and_import_remap_singers_rows_groups_and_offsets(duet):
    source = duet.tracks[0]
    source.axis_groups = auto_groups(duet, source)
    source.sentences[1].aux_role = "x-translation"
    source.sentences[1].aux_parent_id = source.sentences[0].id
    duet.global_offset_ms = 100
    target = Project(global_offset_ms=-80)
    target.singers[0].name = "主歌"
    copies, singers = import_tracks(target, duet, [source.id])
    clone = copies[0]
    assert len(singers) == 2 and len(target.singers) == 1
    assert clone.id != source.id
    assert clone.sentences[0].id != source.sentences[0].id
    assert clone.sentences[1].aux_parent_id == clone.sentences[0].id
    assert clone.sentences[0].characters[0].singer_id == target.singers[0].id
    assert clone.axis_groups[0].singer_ids == [target.singers[0].id]
    assert clone.axis_groups[0].id != source.axis_groups[0].id
    assert row_times(clone.sentences[0]) == (180, 880)
    assert clone.sentences[0].characters[0].global_timestamps == [100]
    assert row_times(source.sentences[0]) == (0, 700)
    target.singers[0].backend_number = 6
    previous_numbers = [s.backend_number for s in singers]
    command = TrackLayoutCommand(
        target, "导入", tracks=[*target.tracks, *copies], singers=singers
    )
    command.execute()
    assert [s.backend_number for s in target.singers] == [6, 7, 8]
    assert [s.id for s in target.singers[1:]] == [s.id for s in singers]
    assert [s.backend_number for s in singers] == previous_numbers
    command.undo()
    assert [s.backend_number for s in target.singers] == [6]
    command.execute()
    assert [s.backend_number for s in target.singers] == [6, 7, 8]
    another = derive_track(clone, "B", "copy")
    another.sentences[0].characters[0].timestamps[0] = 500
    assert another.sentences[1].aux_parent_id == another.sentences[0].id
    assert clone.sentences[0].characters[0].timestamps == [180]


def test_validation_only_checks_selected_tracks_and_groups(duet):
    a, b = duet.tracks
    for row in duet.iter_all_sentences():
        row.characters[0].needs_guide = True
    b.axis_groups = [AxisGroup("歌", [duet.singers[1].id], True)]
    scopes, marks = ExportService.prepare_track_validation(duet, [b.id])
    assert marks == [("B", 1, 0)]
    assert len(scopes) == 1
    assert scopes[0][1].sentences[1].characters[0] is b.sentences[1].characters[0]
    assert all(len(row.characters) == 1 for row in duet.iter_all_sentences())
    assert duet.active_track is a


@pytest.mark.parametrize(
    ("mode", "expected"),
    [
        ("time", ["甲", "乙", "丙", "天", "地"]),
        ("layers", ["甲", "乙", "丙", "天", "地"]),
        ("interleave", ["甲", "天", "乙", "地", "丙"]),
        ("joined", ["甲 / 天", "乙 / 地", "丙"]),
        ("multiline", ["甲\n天", "乙\n地", "丙"]),
        ("same_time", ["甲", "天", "乙", "地", "丙"]),
        ("ttml", ["甲", "乙", "丙", "天", "地"]),
    ],
)
def test_combined_output_views_are_read_only(duet, mode, expected):
    a, b = duet.tracks
    b.sentences.pop()
    duet.select_track(b.id)
    a.visible = False
    before = SugProjectParser.serialize(duet)
    view, options = combine_tracks(
        duet, [a.id, b.id], mode, roles={a.id: "main", b.id: "x-translation"}
    )
    assert [row.text for row in view.sentences] == expected
    if mode == "same_time":
        assert row_times(view.sentences[1]) == (0, 700)
    elif mode == "layers":
        assert options["ass_styles"][b.sentences[0].id] == (1, "B")
    elif mode == "ttml":
        assert view.sentences[3].aux_role == "x-translation"
        assert view.sentences[3].aux_parent_id == a.sentences[0].id
    assert SugProjectParser.serialize(duet) == before


def test_empty_group_and_missing_members_have_distinct_export_scope(duet):
    a, b = duet.tracks
    a.axis_groups = [AxisGroup("所有启用", [], True)]
    b.axis_groups = [AxisGroup("已删除", ["missing"], True)]
    duet.singers[-1].enabled = False
    outputs = track_plan(duet)["outputs"]
    assert outputs[0]["singer_ids"] == [s.id for s in duet.singers[:2]]
    assert outputs[1]["singer_ids"] == []
    for row in duet.iter_all_sentences():
        row.characters[0].needs_guide = True
    _, marks = ExportService.prepare_track_validation(duet)
    assert marks == [("A", 0, 0), ("A", 1, 0)]
    b.axis_groups.clear()
    assert track_plan(duet)["outputs"][1]["singer_ids"] is None


def test_romaji_uses_ruby_parts_not_letters_and_preserves_timing_and_spaces(duet):
    lead, harmony = duet.singers[:2]
    row = line("風の 　音 ", lead.id)
    row.song_part = "A"
    wind, particle, space, wide, sound, tail = row.characters
    wind.check_count = sound.check_count = 2
    wind.ruby = Ruby([RubyPart("か"), RubyPart("ぜ")])
    sound.ruby = Ruby([RubyPart("お"), RubyPart("と")])
    sound.singer_id = harmony.id
    sound.force_singer_tag = True
    for ch in (space, wide, tail):
        ch.check_count = 0
    for ch, times in [(wind, [0, 180]), (particle, [330]), (sound, [730, 950])]:
        for time in times:
            ch.add_timestamp(time)
    particle.is_sentence_end = True
    particle.set_sentence_end_ts(570)
    tail.set_sentence_end_ts(1240)
    wind.selected_checkpoint_idx = 1
    for ch in row.characters:
        ch.set_offset(-80)
    source = duet.active_track
    source.sentences = [
        row,
        Sentence(singer_id=lead.id, template_start_ms=1300, template_end_ms=1800),
    ]
    before = deepcopy(source)
    track = derive_track(source, "罗马音", "romaji")
    new, blank = track.sentences
    assert source == before and wind.selected_checkpoint_idx == 1
    assert new.id != row.id and new.song_part == row.song_part
    assert new.text == "kazeno 　oto "
    assert [word.text for word in new.words] == [
        "ka",
        "ze",
        "no",
        " ",
        "　",
        "o",
        "to",
        " ",
    ]
    assert [c.check_count for c in new.characters] == [
        1,
        0,
        1,
        0,
        1,
        0,
        0,
        0,
        1,
        1,
        0,
        0,
    ]
    assert [c.timestamps for c in new.characters if c.check_count] == [
        [0],
        [180],
        [330],
        [730],
        [950],
    ]
    assert [
        (i, c.sentence_end_ts)
        for i, c in enumerate(new.characters)
        if c.is_sentence_end
    ] == [(5, 570), (11, 1240)]
    assert [t for ch in new.characters for t in ch.all_global_timestamps] == [
        0,
        100,
        250,
        490,
        650,
        870,
        1160,
    ]
    assert all(c.singer_id == harmony.id for c in new.characters[8:11])
    assert new.characters[8].force_singer_tag and not new.characters[9].force_singer_tag
    assert all(not c.ruby and c.selected_checkpoint_idx is None for c in new.characters)
    assert new.characters[-1].is_line_end
    assert not blank.characters and row_times(blank) == (1300, 1800)
    duet.tracks.append(track)
    loaded = SugProjectParser._dict_to_project(SugProjectParser.serialize(duet))
    saved = loaded.track_by_id(track.id).sentences[0]
    assert saved.text == new.text
    assert [
        (c.check_count, c.all_timestamps, c.linked_to_next) for c in saved.characters
    ] == [(c.check_count, c.all_timestamps, c.linked_to_next) for c in new.characters]


def test_romaji_keeps_silent_beats_without_inventing_missing_times():
    row = line("声あ")
    voice, vowel = row.characters
    voice.check_count = 4
    voice.ruby = Ruby([RubyPart("こ"), RubyPart("＾"), RubyPart("え"), RubyPart("^")])
    voice.add_timestamp(130)
    voice.add_timestamp(310)
    vowel.check_count = 0
    source = LyricTrack(name="主轴", sentences=[row])
    result = derive_track(source, "R", "romaji").sentences[0]
    assert result.text == "koea"
    assert [c.check_count for c in result.characters] == [1, 1, 2, 0]
    assert [c.timestamps for c in result.characters] == [[130], [310], [], []]
    assert (
        result.characters[-1].is_sentence_end
        and result.characters[-1].sentence_end_ts is None
    )


def test_romaji_respects_conversion_settings_and_does_not_join_across_spaces():
    row = line("キャー き ゃ ｶﾞｯﾂ Go!")
    for i, ch in enumerate(row.characters):
        if ch.char in "ャﾞ ":
            ch.check_count = 0
        else:
            ch.add_timestamp(i * 100)
    row.characters[-1].set_sentence_end_ts(2200)
    source = LyricTrack(name="主轴", sentences=[row])
    opts = RomajiOptions(repeat_long_vowels=False, uppercase=True)
    new = derive_track(source, "R", "romaji", opts).sentences[0]
    assert new.text == "KYA- KI YA GATTSU Go!"
    assert [c.timestamps for c in new.characters[:4]] == [[0], [], [], [200]]
    assert [t for c in new.characters for t in c.all_timestamps] == [
        t for c in row.characters for t in c.all_timestamps
    ]


def test_romaji_linked_kanji_and_unannotated_foreign_words():
    row = line("今日へ Hey")
    lead, covered, particle, space, h, e, y = row.characters
    lead.ruby = Ruby([RubyPart("きょ"), RubyPart("う")])
    lead.linked_to_next = True
    lead.check_count = 2
    covered.check_count = space.check_count = 0
    h.linked_to_next = e.linked_to_next = True
    e.check_count = y.check_count = 0
    for i, ch in enumerate([lead, lead, particle, h]):
        ch.add_timestamp(100 * i)
    new = derive_track(
        LyricTrack(name="主轴", sentences=[row]), "R", "romaji"
    ).sentences[0]
    assert new.text == "kyoue Hey"
    assert [w.text for w in new.words][-1] == "Hey"
    assert [(ch.char, ch.timestamps) for ch in new.characters if ch.check_count] == [
        ("k", [0]),
        ("u", [100]),
        ("e", [200]),
        ("H", [300]),
    ]
