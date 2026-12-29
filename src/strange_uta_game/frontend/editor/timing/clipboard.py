"""打轴界面按歌词顺序复制和粘贴字符。"""

from __future__ import annotations

from copy import copy
from dataclasses import dataclass

from strange_uta_game.backend.application.lyric_tracks import is_blank_row
from strange_uta_game.backend.domain import Character, Sentence


def copy_rows(
    sentences: list[Sentence], ranges: list[tuple[int, int, int]], *, extended: bool
) -> dict[int, list[Character]]:
    """同一行的多个选段直接拼接。连续划选保留空行，点选跳过未选的行。"""
    rows: dict[int, list[Character]] = {}
    if ranges and not extended:
        rows = {i: [] for i in range(ranges[0][0], ranges[-1][0] + 1)}
    for line, first, last in ranges:
        segment = sentences[line].characters[first:last + 1]
        # 仅复制选段内部的连词，末字的下一字不在选段里。
        if segment[-1].linked_to_next:
            segment[-1] = copy(segment[-1])
            segment[-1].linked_to_next = False
        rows.setdefault(line, []).extend(segment)
    return rows

def prepare_cut(chars: list[Character], first: int, last: int) -> None:
    """删掉一段后，只有原本属于同一词的前后两字才继续相连。"""
    if first > 0 and chars[first - 1].linked_to_next:
        chars[first - 1].linked_to_next = last + 1 < len(chars) and all(
            ch.linked_to_next for ch in chars[first:last + 1]
        )

def _fix_line_end(chars: list[Character]) -> None:
    for ch in chars:
        ch.is_line_end = False
    if chars:
        chars[-1].is_line_end = True
        chars[-1].linked_to_next = False

@dataclass
class PasteTarget:
    """首段用左闭右开区间，可跨行。其余点选段沿用预览的行内闭区间。"""

    line: int
    start: int
    end_line: int
    stop: int
    other_ranges: list[tuple[int, int, int]]

    def insert(self, sentences: list[Sentence], rows: list[list[Character]]) -> None:
        # 从后往前移除其余点选段。替换不调用 delete_character，
        # 避免把被替换字上的停顿点转给选区外的字。
        for line, first, last in reversed(self.other_ranges):
            chars = sentences[line].characters
            prepare_cut(chars, first, last)
            del chars[first:last + 1]
            if not chars:
                del sentences[line]
            else:
                _fix_line_end(chars)

        original = sentences[self.line:self.end_line + 1]
        prefix = original[0].characters[:self.start]
        suffix = original[-1].characters[self.stop:]
        result = []
        for i, row in enumerate(rows):
            chars = list(row)
            if i == 0:
                chars = prefix + chars
            if i == len(rows) - 1:
                # 左侧连词由前一个字保留。右侧沿用原来紧挨后文的字的标记：
                # 插入时是插入点前的字，替换时是选区末字。
                if row and suffix:
                    chars[-1].linked_to_next = (
                        self.stop > 0 and original[-1].characters[self.stop - 1].linked_to_next
                    )
                chars.extend(suffix)
            _fix_line_end(chars)

            # 原地复制粘贴时保留行 ID、段落和辅助行关联。行数变化时
            # 保留首尾两行，新插入的行沿用首行的段落。
            if i == 0 or len(rows) == len(original):
                sentence = original[i]
            elif i == len(rows) - 1 and len(original) > 1:
                sentence = original[-1]
            else:
                singer = chars[0].singer_id if chars else ""
                sentence = Sentence(
                    singer_id=singer or original[0].singer_id,
                    song_part=original[0].song_part,
                )
            sentence.characters = chars
            result.append(sentence)
        sentences[self.line:self.end_line + 1] = result

def paste_target(
    sentences: list[Sentence],
    current: tuple[int, int],
    ranges: list[tuple[int, int, int]],
    *,
    extended: bool,
    before: tuple[int, int] | None,
) -> PasteTarget | None:
    """单字后插入，多字替换。右键指定插入位置时忽略选区。"""
    if before is not None:
        line, pos = before
    elif ranges:
        line, first, last = ranges[0]
        if len(ranges) > 1 or first != last:
            if extended:
                return PasteTarget(line, first, line, last + 1, ranges[1:])
            return PasteTarget(line, first, ranges[-1][0], ranges[-1][2] + 1, [])
        pos = first + 1
    else:
        line, index = current
        pos = index + 1

    if not 0 <= line < len(sentences):
        return None
    length = len(sentences[line].characters)
    if is_blank_row(sentences[line]):
        return PasteTarget(line, 0, line, length, [])
    pos = max(0, min(pos, length))
    return PasteTarget(line, pos, line, pos, [])
