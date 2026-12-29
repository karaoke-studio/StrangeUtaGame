"""按行给同一演唱者的连续歌词添加装饰文本。"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from dataclasses import dataclass

from strange_uta_game.backend.domain import Character, Sentence
from strange_uta_game.backend.domain.graphemes import split_graphemes


@dataclass(frozen=True)
class SingerDecoration:
    """空字符串关闭该侧装饰。时间为 None 时只插文字，0 表示沿用原时间。"""

    singer_id: str
    prefix: str = "（"
    suffix: str = "）"
    advance_ms: int | None = None
    delay_ms: int | None = None


def singer_spans(sentence: Sentence, singer_id: str) -> Iterator[tuple[int, int]]:
    """按逐字演唱者找出行内的左闭右开区间，跳过纯空白占位段。"""
    chars = sentence.characters
    i = 0
    while i < len(chars):
        if (chars[i].singer_id or sentence.singer_id) != singer_id:
            i += 1
            continue
        start = i
        while (
            i < len(chars) and (chars[i].singer_id or sentence.singer_id) == singer_id
        ):
            i += 1
        if any(ch.char.strip() for ch in chars[start:i]):
            yield start, i


def _time_suffix(run: list[Character], suffix: list[Character], delay_ms: int) -> None:
    # 忽略段尾无节奏点的标点等。只有最后一个打轴点是停顿时才迁移，
    # 保留段内的呼吸停顿和其后的普通时间戳。
    tail = next((ch for ch in reversed(run) if ch.total_timing_points), None)
    anchor = next(
        (t for ch in reversed(run) for t in reversed(ch.all_timestamps)), None
    )
    if tail is not None and tail.is_sentence_end:
        if tail.sentence_end_ts is not None:
            suffix[0].check_count = 1
            suffix[0].add_timestamp(tail.sentence_end_ts)
        tail.is_sentence_end = False
        tail.clear_sentence_end_ts()

    suffix[-1].is_sentence_end = True
    if anchor is not None:
        suffix[-1].set_sentence_end_ts(anchor + delay_ms)


def insert_singer_decoration(
    sentences: Iterable[Sentence], options: SingerDecoration
) -> int:
    """原地修改指定歌词轴，返回插入的段数。所有时间均取自装饰前的本段。"""
    prefix = split_graphemes(options.prefix)
    suffix = split_graphemes(options.suffix)
    if not prefix and not suffix:
        return 0

    def make_chars(units: list[str]) -> list[Character]:
        return [
            Character(char=unit, singer_id=options.singer_id, check_count=0)
            for unit in units
        ]

    count = 0
    for sentence in sentences:
        chars = sentence.characters
        result: list[Character] = []
        previous = 0
        for start, end in singer_spans(sentence, options.singer_id):
            run = chars[start:end]
            before = make_chars(prefix)
            after = make_chars(suffix)
            # 只断开插入位置跨演唱者的连词，避免全文本编辑把装饰并进前一个词。
            # 手动添加的段首演唱者标签随段首前移，防止输出两个同名标签。
            if before:
                if start:
                    chars[start - 1].linked_to_next = False
                if run[0].force_singer_tag:
                    before[0].force_singer_tag = True
                    run[0].force_singer_tag = False
            if after:
                run[-1].linked_to_next = False
            if before and options.advance_ms is not None:
                before[0].check_count = 1
                first = next((t for ch in run for t in ch.all_timestamps), None)
                if first is not None:
                    before[0].add_timestamp(max(0, first - options.advance_ms))
            if after and options.delay_ms is not None:
                _time_suffix(run, after, options.delay_ms)
            if after and end == len(chars):
                run[-1].is_line_end = False
                after[-1].is_line_end = True

            result.extend(chars[previous:start])
            result.extend(before)
            result.extend(run)
            result.extend(after)
            previous = end
            count += 1
        if previous:
            result.extend(chars[previous:])
            chars[:] = result
    return count
