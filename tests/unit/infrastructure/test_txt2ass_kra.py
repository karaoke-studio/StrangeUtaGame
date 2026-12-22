"""RhythmicaLyrics 的 txt2ass 用 KRA。例子使用独立编写的短句。"""

from copy import deepcopy

import pytest

from strange_uta_game.backend.application.project_import_service import (
    ProjectImportService,
)
from strange_uta_game.backend.domain import Project, Ruby, RubyPart, Sentence
from strange_uta_game.backend.infrastructure.exporters import Txt2AssExporter
from strange_uta_game.backend.infrastructure.parsers.lyric_parser import (
    KRAParser,
    LyricParserFactory,
    NicokaraParser,
    parse_to_sentences,
)
from strange_uta_game.frontend.editor.timing.lyric_loader import (
    detect_lyric_format,
    parse_lyric_content,
)

_YESTERDAY = "[00:00:00]昨日[00:00:00]([00:00:00]きのう[00:01:25])[00:01:25]"
_FLOWER = "[00:01:25]花[00:01:25]([00:01:25]はな[00:02:50])[00:02:50]"


def test_kra_file_recovers_linked_ruby_without_extra_beats(tmp_path):
    path = tmp_path / "example.KRA"
    path.write_bytes((_YESTERDAY + "は[00:02:00]\r\n\r\n" + _FLOWER + "\r\n").encode("cp932"))
    assert not LyricParserFactory.detect_nicokara(str(path))
    first, blank, last = ProjectImportService.load_lyrics_from_file(str(path), "solo")
    assert [first.text, blank.text, last.text] == ["昨日は", "", "花"]
    head, tail, following = first.characters
    assert head.linked_to_next and not tail.linked_to_next
    assert head.ruby.text == "きのう" and len(head.ruby.parts) == 1
    assert [c.check_count for c in first.characters] == [1, 0, 1]
    assert [c.timestamps for c in first.characters] == [[0], [], [1250]]
    assert not head.is_sentence_end and not tail.is_sentence_end
    assert following.sentence_end_ts == 2000
    assert last.characters[0].all_global_timestamps == [1250, 2500]
    assert last.characters[0].ruby.text == "はな"


def test_clipboard_ruby_uses_shared_boundary_and_applies_compensation_once():
    text = _YESTERDAY + _FLOWER.removeprefix("[00:01:25]")
    assert detect_lyric_format(text) == "txt2ass"
    assert not NicokaraParser.is_nicokara_format(text)
    lines, nicokara, singers, meta = parse_lyric_content(text, "s", software_compensation_ms=50)
    assert not nicokara and not singers and meta["prompt_ruby_choice"]
    assert lines[0].text == "昨日花"
    head, tail, flower = lines[0].characters
    assert head.all_global_timestamps == [0] and tail.all_timestamps == []
    assert flower.all_global_timestamps == flower.ruby.timestamps == [1200, 2450]


def test_copied_closing_tag_does_not_time_intervening_punctuation():
    (line,) = parse_to_sentences(KRAParser().parse(_FLOWER + "」[00:02:50]"), "s")
    assert line.text == "花」"
    flower, quote = line.characters
    assert flower.timestamps == [1250] and flower.ruby.text == "はな"
    assert quote.check_count == 0 and not quote.timestamps
    assert quote.sentence_end_ts == 2500


def test_plain_kra_keeps_spaces_and_midline_release_without_nicokara_metadata():
    text = "[00:00:00]Tea [00:01:00][00:02:00]　[00:02:20]time![00:03:00]"
    assert detect_lyric_format(text) == "nicokara"  # 仅有冒号标签，粘贴时沿用原判定
    lines, nicokara, _, meta = parse_lyric_content(text, "s", file_suffix=".KRA")
    assert not nicokara and "_nicokara_raw_meta" not in meta
    line = lines[0]
    assert line.text == "Tea 　time!"
    assert line.characters[3].all_timestamps == [1000]
    assert line.characters[3].check_count == 0
    assert line.characters[4].timestamps == [2000]
    assert line.characters[-1].all_timestamps == [3000]
    assert sum(c.check_count for c in line.characters) == 3


@pytest.mark.parametrize("literal", [
    "[00:03:00]歌(うた)[00:04:00]",
    "[00:03:00]歌[00:03:20]([00:03:20]うた[00:04:00])[00:04:00]",
    "[00:03:00]歌[00:03:00]([00:03:00]うた[00:04:00])[00:04:10]",
])
def test_lookalikes_remain_literal_even_in_a_ruby_file(literal):
    assert detect_lyric_format(literal) == "nicokara"
    line = KRAParser().parse(_FLOWER + "\n" + literal)[1]
    assert line.text == "歌(うた)" and not line.ruby_map


def test_ordinary_enhanced_kra_still_uses_lrc_rules():
    text = "[offset:100]\n[00:01.00]<00:01.00>花<00:02.00>火<00:03.00>"
    (line,) = parse_to_sentences(KRAParser().parse(text), "solo")
    assert line.text == "花火"
    assert [ch.all_timestamps for ch in line.characters] == [[900], [1900, 2900]]


def test_export_combines_linked_ruby_and_shares_the_next_tag(tmp_path):
    project = Project()
    sentence = Sentence.from_text("昨日花", project.singers[0].id)
    head, tail, flower = sentence.characters
    head.linked_to_next = True
    head.set_check_count(3)
    head.set_ruby(Ruby(parts=[RubyPart(text=s) for s in ("き", "^", "の")]))
    for ms in (0, 250, 400):
        head.add_timestamp(ms)
    tail.set_ruby(Ruby(parts=[RubyPart(text="う")]))
    tail.add_timestamp(850)
    flower.set_ruby(Ruby(parts=[RubyPart(text="はな")]))
    flower.add_timestamp(1250)
    flower.set_sentence_end_ts(2500)
    project.add_sentence(sentence)
    before = deepcopy(project)

    path = tmp_path / "linked.kra"
    Txt2AssExporter().export(project, str(path))
    expected = _YESTERDAY + _FLOWER.removeprefix("[00:01:25]") + "\r\n"
    assert path.read_bytes() == expected.encode()
    assert project == before


def test_roundtrip_preserves_pause_and_untimed_punctuation(tmp_path):
    source = _YESTERDAY + "[00:01:50]と[00:02:00]\r\n\r\n" + _FLOWER + "」[00:02:50]\r\n"
    project = Project()
    for sentence in parse_to_sentences(KRAParser().parse(source), project.singers[0].id):
        project.add_sentence(sentence)
    path = tmp_path / "roundtrip.kra"
    Txt2AssExporter().export(project, str(path))
    assert path.read_bytes() == source.encode()


@pytest.mark.parametrize(("next_ms", "end"), [(2500, "00:02:50"), (800, "00:01:25")])
def test_unreleased_ruby_can_borrow_next_line_without_going_backwards(tmp_path, next_ms, end):
    project = Project()
    flower = Sentence.from_text("花", project.singers[0].id)
    flower.characters[0].add_timestamp(1250)
    flower.characters[0].set_ruby(Ruby(parts=[RubyPart(text="はな")]))
    following = Sentence.from_text("が", project.singers[0].id)
    following.characters[0].add_timestamp(next_ms)
    project.add_sentence(flower)
    project.add_sentence(following)

    path = tmp_path / "overlap.kra"
    Txt2AssExporter().export(project, str(path))
    assert path.read_text(encoding="utf-8").splitlines()[0] == _FLOWER.replace("00:02:50", end)
