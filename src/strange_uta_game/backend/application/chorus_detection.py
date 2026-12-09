"""按符号自动识别和声（演唱者管理）。

对标 karaoke-studio 第 5 步字幕渲染的 ``AutoChorus``（规则逆向自
NicoKaraMaker3），这里把同一套逻辑落在 SUG 的演唱者数据上：把成对符号
之间的字符（**含符号本身**）分配给「和声」演唱者。

四条边界与渲染侧一致：

* 起止是**字符集合**而不是字符串 —— 默认起始 ``（(``、结束 ``）)``，全角半角
  都认，可在「设置 → 打轴 → 和声识别」里改；
* 符号自己也算在和声段里；
* 一行里没闭合就结束本行扫描（不再往后找）；
* 收口后从结束符号的下一个字符接着扫，所以**一行可以有多段**；不支持嵌套，
  遇到的第一个结束字符就收口。

与渲染侧唯一的差别：演唱者分配没有「空角色」概念（每个字符总有歌手），
因此命中即覆盖 —— 这是本功能与「演唱者管理」一致的既定语义。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Optional, Sequence

from strange_uta_game.backend.domain import Project, Singer

__all__ = [
    "DEFAULT_CHORUS_BEGIN_CHARS",
    "DEFAULT_CHORUS_END_CHARS",
    "DEFAULT_CHORUS_SINGER_KEYWORDS",
    "DEFAULT_CHORUS_SINGER_NAME",
    "ChorusSpan",
    "apply_chorus_singer",
    "detect_chorus_spans",
    "detect_project_chorus_spans",
    "is_chorus_singer_name",
    "normalize_chorus_symbols",
    "pick_chorus_singer",
]

#: 默认起止符号（全角与半角圆括号都认）。
DEFAULT_CHORUS_BEGIN_CHARS = "（("
DEFAULT_CHORUS_END_CHARS = "）)"

#: 自动新建和声演唱者时使用的名字（源语言；显示时由调用方 ``tr``）。
DEFAULT_CHORUS_SINGER_NAME = "和声"

#: 挑选已有和声演唱者时认的关键词（中 / 日 / 英）。
DEFAULT_CHORUS_SINGER_KEYWORDS = ("和声", "コーラス", "chorus", "harmony")


@dataclass(frozen=True)
class ChorusSpan:
    """一段和声在行内的字符下标区间，**含**首尾两个符号。"""

    start: int
    end: int
    """闭区间的右端 —— 结束符号自己的下标。"""

    def indices(self) -> range:
        return range(self.start, self.end + 1)


def detect_chorus_spans(
    texts: Sequence[str],
    *,
    begin_chars: str = DEFAULT_CHORUS_BEGIN_CHARS,
    end_chars: str = DEFAULT_CHORUS_END_CHARS,
) -> list[ChorusSpan]:
    """从一行的字符文本序列里找出所有和声段。

    ``texts`` 是逐字符的文本（一般就是 ``[c.char for c in sentence.characters]``）。
    成员判断沿用与渲染侧一致的 Python 子串语义：符号总是单独一个字符；
    多码点字素簇若恰好包含符号字符，也会被视为符号（与
    ``subtitle_render`` 的 AutoChorus 行为一致）。
    """
    if not begin_chars or not end_chars:
        return []
    spans: list[ChorusSpan] = []
    index = 0
    total = len(texts)
    while index < total:
        if texts[index] not in begin_chars:
            index += 1
            continue
        closing = index + 1
        while closing < total and texts[closing] not in end_chars:
            closing += 1
        if closing >= total:
            # 没闭合：本行剩下的部分整个放弃（与 N3 / 渲染侧一致）。
            break
        spans.append(ChorusSpan(index, closing))
        index = closing + 1
    return spans


def is_chorus_singer_name(name: object) -> bool:
    """名字是否像「和声」演唱者（关键词包含匹配，忽略大小写）。"""
    text = str(name or "").strip().lower()
    if not text:
        return False
    return any(keyword.lower() in text for keyword in DEFAULT_CHORUS_SINGER_KEYWORDS)


def normalize_chorus_symbols(value: object) -> str:
    """规范化识别符号：去掉所有空白字符。

    符号按**字符集合**匹配，空白几乎总是误输入（例如粘贴成 ``" （("`` 或
    ``"（ ("``）。去空白后仍可能为空，由调用方决定回落默认值还是提示用户。
    """
    return "".join(str(value or "").split())


def pick_chorus_singer(singers: Iterable[Singer]) -> Optional[Singer]:
    """在已有演唱者里挑一个和声演唱者；都不像返回 ``None``。

    优先启用、非 TTML 辅助角色的演唱者；同优先级按列表顺序取第一个。
    """
    candidates = [
        singer
        for singer in singers
        if is_chorus_singer_name(getattr(singer, "name", ""))
    ]
    if not candidates:
        return None

    def _rank(singer: Singer) -> tuple[int, int, int]:
        enabled = bool(getattr(singer, "enabled", True))
        auxiliary = bool(getattr(singer, "ttml_role", ""))
        canonical = (
            0
            if str(getattr(singer, "name", "") or "").strip()
            == DEFAULT_CHORUS_SINGER_NAME
            else 1
        )
        return (0 if enabled else 1, 1 if auxiliary else 0, canonical)

    return min(candidates, key=_rank)


def detect_project_chorus_spans(
    project: Project,
    *,
    begin_chars: str = DEFAULT_CHORUS_BEGIN_CHARS,
    end_chars: str = DEFAULT_CHORUS_END_CHARS,
) -> dict[int, list[ChorusSpan]]:
    """扫描整个工程，返回 ``{行号: 和声段列表}``。

    跳过空行与 TTML 辅助角色行（翻译 / 音译 / 和声副轴）：它们本来就是
    独立的一行文字，不参与主歌词的括号识别。
    """
    result: dict[int, list[ChorusSpan]] = {}
    if not begin_chars or not end_chars:
        return result
    for row, sentence in enumerate(getattr(project, "sentences", []) or []):
        if bool(getattr(sentence, "is_auxiliary", False)):
            continue
        characters = getattr(sentence, "characters", []) or []
        if not characters:
            continue
        spans = detect_chorus_spans(
            [ch.char for ch in characters],
            begin_chars=begin_chars,
            end_chars=end_chars,
        )
        if spans:
            result[row] = spans
    return result


def apply_chorus_singer(
    project: Project,
    spans: dict[int, list[ChorusSpan]],
    singer_id: str,
) -> tuple[int, ...]:
    """把 ``spans`` 覆盖写为 ``singer_id``，返回实际改动的行号。

    整行字符都被和声段覆盖时，连行级 ``sentence.singer_id`` 一起改
    （Nicokara 导出 / 分轴过滤按行级歌手判定）。没有变化时返回空元组。
    """
    changed_rows: list[int] = []
    sentences = getattr(project, "sentences", []) or []
    for row, row_spans in spans.items():
        if row < 0 or row >= len(sentences):
            continue
        sentence = sentences[row]
        characters = getattr(sentence, "characters", []) or []
        covered: set[int] = set()
        changed = False
        for span in row_spans:
            for index in span.indices():
                if index < 0 or index >= len(characters):
                    break
                covered.add(index)
                character = characters[index]
                # 字符本身已是目标、但 ruby.singer_id 还是旧值时也要推送，
                # 否则历史工程里的注音颜色不会跟着变。
                ruby_stale = (
                    character.ruby is not None and character.ruby.singer_id != singer_id
                )
                if character.singer_id == singer_id and not ruby_stale:
                    continue
                character.singer_id = singer_id
                if character.ruby:
                    character.push_to_ruby()
                changed = True
        if covered and len(covered) == len(characters):
            if sentence.singer_id != singer_id:
                sentence.singer_id = singer_id
                changed = True
        if changed:
            changed_rows.append(row)
    return tuple(changed_rows)
