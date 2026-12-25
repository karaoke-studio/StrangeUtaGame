"""打轴界面按歌词顺序复制和粘贴字符。"""

from __future__ import annotations

from strange_uta_game.backend.domain import Character, Sentence

def copy_rows(
    sentences: list[Sentence], ranges: list[tuple[int, int, int]], *, extended: bool
) -> dict[int, list[Character]]:
    """同一行的多个选段直接拼接。连续划选保留空行，点选跳过未选的行。"""
    rows: dict[int, list[Character]] = {}
    if ranges and not extended:
        rows = {i: [] for i in range(ranges[0][0], ranges[-1][0] + 1)}
    for line, first, last in ranges:
        rows.setdefault(line, []).extend(sentences[line].characters[first:last + 1])
    return rows
