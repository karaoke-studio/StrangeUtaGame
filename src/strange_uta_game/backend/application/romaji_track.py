"""由注音派生可独立打轴的罗马音歌词。"""

from __future__ import annotations

from copy import deepcopy
from itertools import groupby

from strange_uta_game.backend.domain import Character, Sentence
from strange_uta_game.backend.domain.graphemes import split_graphemes
from strange_uta_game.backend.domain.models import (
    get_ruby_pause_char,
    pause_char_variants,
)
from strange_uta_game.backend.infrastructure.parsers.romaji import (
    HALFWIDTH_VOICING_MARKS,
    RomajiOptions,
    romanize_sentence_to_self_ruby,
)
from strange_uta_game.backend.infrastructure.parsers.text_splitter import (
    CharType,
    get_char_type,
)


def _separator(ch: Character) -> bool:
    # 转换器只拼接注音。显式断开空格、标点和外文，避免「き ゃ」被吞成 kya。
    if ch.char.isspace():
        return True
    if ch.ruby or ch.char in HALFWIDTH_VOICING_MARKS:
        return False
    return len(ch.char) != 1 or get_char_type(ch.char) in (
        CharType.ALPHABET,
        CharType.NUMBER,
        CharType.SYMBOL,
        CharType.OTHER,
        CharType.HANGUL,
    )


def _romanized_characters(source: Sentence, options: RomajiOptions | None):
    chars = deepcopy(source.characters)
    for separator, run in groupby(chars, key=_separator):
        if not separator:
            part = Sentence(singer_id=source.singer_id, characters=list(run))
            romanize_sentence_to_self_ruby(part, options=options)
    return chars


def _covered_kanji(source: Sentence) -> set[int]:
    """整词读音挂在一个字上时，省去同词中已由该读音覆盖的汉字。"""
    return {
        id(ch)
        for word in source.words
        if word.has_ruby
        for ch in word.characters
        if not ch.ruby
        and len(ch.char) == 1
        and get_char_type(ch.char) == CharType.KANJI
    }


def _append_part(chars: list[Character], text: str, original: Character) -> None:
    glyphs = split_graphemes(text)
    for index, glyph in enumerate(glyphs):
        ch = Character(
            char=glyph,
            singer_id=original.singer_id,
            check_count=0,
            linked_to_next=index + 1 < len(glyphs)
            and not (glyph.isspace() or glyphs[index + 1].isspace()),
            is_rest=original.is_rest,
            is_guide=original.is_guide,
        )
        ch.set_offset(original._global_offset_ms)
        chars.append(ch)


def romaji_row(source: Sentence, options: RomajiOptions | None = None) -> Sentence:
    """按原 RubyPart 的索引投射节奏点。每段只有首字母起拍，停顿另落在末字母。"""
    row = Sentence(
        singer_id=source.singer_id,
        song_part=source.song_part,
        template_start_ms=source.template_start_ms,
        template_end_ms=source.template_end_ms,
    )
    if not source.characters:
        return row
    converted = _romanized_characters(source, options)
    covered = _covered_kanji(source)
    pauses = pause_char_variants(get_ruby_pause_char())
    chars = row.characters
    for i, (original, reading) in enumerate(zip(source.characters, converted)):
        if reading.ruby and not original.char.isspace():
            parts = [p.text for p in reading.ruby.parts]
            for marker in pauses:
                parts = [part.replace(marker, "") for part in parts]
        elif id(original) in covered or (
            original.char in HALFWIDTH_VOICING_MARKS
            and i
            and converted[i - 1].linked_to_next
        ):
            parts = [""]
        else:
            parts = [original.char]

        # 无拍注音随前字走字。即使转换器临时补过自注音，也沿用原字的节奏点。
        count = max(original.check_count, len(original.timestamps))
        if count and original.ruby:
            count = max(count, len(parts))
        start = len(chars)
        anchors = []
        for part in parts:
            first = len(chars)
            _append_part(chars, part, original)
            # 延音占位、被拗音吸收的小假名等没有新字形，仍保留其原有拍。
            anchors.append(first if len(chars) > first else max(start, len(chars) - 1))
        if len(chars) == start and (not chars or chars[-1].is_sentence_end):
            # 单独的无文字停顿无法挂到上一句，保留原字作为载体。
            _append_part(chars, original.char, original)
        if len(chars) > start:
            chars[start].force_singer_tag = original.force_singer_tag
            chars[start].needs_guide = original.needs_guide
        for index in range(count):
            pos = anchors[index] if index < len(anchors) else len(chars) - 1
            owner = chars[min(pos, len(chars) - 1)]
            owner.check_count += 1
            if index < len(original.timestamps):
                owner.add_timestamp(original.timestamps[index])
        tail = chars[-1]
        tail.linked_to_next = reading.linked_to_next
        tail.is_line_end = original.is_line_end
        tail.is_sentence_end = original.is_sentence_end
        if original.sentence_end_ts is not None:
            tail.set_sentence_end_ts(original.sentence_end_ts)
    return row
