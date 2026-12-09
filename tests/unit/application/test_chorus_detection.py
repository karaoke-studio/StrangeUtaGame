"""按符号自动识别和声：括号识别与演唱者分配的纯逻辑。

覆盖与第 5 步字幕渲染 AutoChorus 对齐的四条边界：
- 起止是字符集合（全角 / 半角都认），符号本身算在和声段里；
- 一行没闭合就放弃本行剩余部分；
- 一行可以有多段，不支持嵌套；
- 跳过空行与 TTML 辅助角色行。
另外验证「命中即覆盖」（演唱者分配没有空角色概念）、整行覆盖时同步行级
歌手，以及设置里的默认符号不漂移。
"""

from __future__ import annotations

from strange_uta_game.backend.application.chorus_detection import (
    DEFAULT_CHORUS_BEGIN_CHARS,
    DEFAULT_CHORUS_END_CHARS,
    DEFAULT_CHORUS_SINGER_NAME,
    apply_chorus_singer,
    detect_chorus_spans,
    detect_project_chorus_spans,
    is_chorus_singer_name,
    normalize_chorus_symbols,
    pick_chorus_singer,
)
from strange_uta_game.backend.domain import Project, Ruby, RubyPart, Sentence, Singer


def _singer(name: str, **kwargs) -> Singer:
    return Singer(name=name, color="#FF0000", **kwargs)


def _project(*texts: str) -> tuple[Project, Singer]:
    default = Singer(name="主唱", color="#FF0000", is_default=True)
    project = Project(singers=[default])
    project.sentences = [Sentence.from_text(text, default.id) for text in texts]
    return project, default


# ── 括号识别 ──────────────────────────────────────────────


def test_detect_full_and_half_width_spans():
    texts = list("あ（い）う(え)お")
    spans = detect_chorus_spans(texts)
    assert [(s.start, s.end) for s in spans] == [(1, 3), (5, 7)]


def test_symbols_are_part_of_span():
    texts = ["あ", "（", "い", "）", "う"]
    span = detect_chorus_spans(texts)[0]
    assert list(span.indices()) == [1, 2, 3]


def test_unclosed_span_abandons_row_tail():
    assert detect_chorus_spans(list("あ（い")) == []


def test_multiple_spans_in_one_row():
    spans = detect_chorus_spans(list("(a)(b)"))
    assert [(s.start, s.end) for s in spans] == [(0, 2), (3, 5)]


def test_nested_span_closes_at_first_end_symbol():
    spans = detect_chorus_spans(list("(a(b)c)"))
    assert [(s.start, s.end) for s in spans] == [(0, 4)]


def test_custom_symbols():
    spans = detect_chorus_spans(list("あ【い】う"), begin_chars="【", end_chars="】")
    assert [(s.start, s.end) for s in spans] == [(1, 3)]


def test_empty_symbols_detect_nothing():
    assert detect_chorus_spans(list("（い）"), begin_chars="", end_chars="）") == []


# ── 目标演唱者挑选 ────────────────────────────────────────


def test_is_chorus_singer_name_case_insensitive():
    assert is_chorus_singer_name("Chorus 2")
    assert is_chorus_singer_name("コーラス")
    assert is_chorus_singer_name("和声")
    assert not is_chorus_singer_name("主唱")
    assert not is_chorus_singer_name("")


def test_pick_prefers_enabled_non_auxiliary_singer():
    disabled_harmony = _singer("和声", enabled=False)
    aux_chorus = _singer("コーラス", ttml_role="x-bg")
    plain_harmony = _singer("Harmony")
    singer = pick_chorus_singer([disabled_harmony, aux_chorus, plain_harmony])
    assert singer is plain_harmony


def test_pick_prefers_enabled_over_auxiliary():
    aux_harmony = _singer("和声", ttml_role="x-bg")
    enabled_chorus = _singer("コーラス")
    assert pick_chorus_singer([aux_harmony, enabled_chorus]) is enabled_chorus


def test_pick_prefers_canonical_exact_name():
    """多个关键词候选时优先精确的「和声」，避免撤销/重做后目标漂移。"""
    chorus = _singer("コーラス")
    harmony = _singer("和声")
    assert pick_chorus_singer([chorus, harmony]) is harmony


def test_pick_returns_none_when_no_candidate():
    assert pick_chorus_singer([_singer("主唱"), _singer("司会")]) is None


# ── 整源扫描与分配 ────────────────────────────────────────


def test_project_scan_skips_auxiliary_and_blank_rows():
    project, default = _project("（主）", "（翻译）")
    project.sentences[1].aux_role = "x-translation"
    project.sentences.append(Sentence(singer_id=default.id))
    spans = detect_project_chorus_spans(project)
    assert list(spans) == [0]


def test_project_scan_with_empty_symbols_returns_nothing():
    project, _default = _project("（主）")
    assert detect_project_chorus_spans(project, begin_chars="", end_chars="）") == {}


def test_normalize_chorus_symbols_strips_whitespace():
    assert normalize_chorus_symbols(" （ ( ") == "（("
    assert normalize_chorus_symbols("） )\t") == "）)"
    assert normalize_chorus_symbols(None) == ""
    assert normalize_chorus_symbols("　【】") == "【】"


def test_apply_overwrites_existing_singer():
    """演唱者分配没有空角色：符号内已分配给别人的字也要改成和声。"""
    project, default = _project("あ（い）う")
    other = _singer("伴唱")
    project.singers.append(other)
    project.sentences[0].characters[2].singer_id = other.id

    spans = detect_project_chorus_spans(project)
    changed = apply_chorus_singer(project, spans, other.id)
    assert changed == (0,)
    # 用另一个目标再覆盖一次，验证命中即覆盖。
    target = _singer("和声")
    project.singers.append(target)
    changed = apply_chorus_singer(project, spans, target.id)
    assert changed == (0,)
    assert [c.singer_id for c in project.sentences[0].characters] == [
        default.id,
        target.id,
        target.id,
        target.id,
        default.id,
    ]


def test_apply_updates_line_singer_only_when_fully_covered():
    project, default = _project("（全）", "あ（い）う")
    target = _singer("和声")
    project.singers.append(target)
    spans = detect_project_chorus_spans(project)

    assert apply_chorus_singer(project, spans, target.id) == (0, 1)
    # 整行都在符号内 → 行级歌手也改；部分覆盖保持原行级歌手。
    assert project.sentences[0].singer_id == target.id
    assert project.sentences[1].singer_id == default.id


def test_apply_returns_empty_when_already_assigned():
    project, _default = _project("あ（い）う")
    target = _singer("和声")
    project.singers.append(target)
    spans = detect_project_chorus_spans(project)

    assert apply_chorus_singer(project, spans, target.id) == (0,)
    assert apply_chorus_singer(project, spans, target.id) == ()


def test_apply_pushes_singer_to_ruby():
    project, _default = _project("（い）")
    target = _singer("和声")
    project.singers.append(target)
    character = project.sentences[0].characters[1]
    character.set_ruby(Ruby(parts=[RubyPart(text="イ")]))

    spans = detect_project_chorus_spans(project)
    apply_chorus_singer(project, spans, target.id)

    assert character.singer_id == target.id
    assert character.ruby.singer_id == target.id


def test_apply_syncs_stale_ruby_for_already_assigned_char():
    """字符已是目标、但 ruby.singer_id 陈旧时也要推送（历史工程数据）。"""
    project, _default = _project("（い）")
    target = _singer("和声")
    project.singers.append(target)
    character = project.sentences[0].characters[1]
    character.singer_id = target.id
    character.set_ruby(Ruby(parts=[RubyPart(text="イ")]))
    character.ruby.singer_id = "stale"

    spans = detect_project_chorus_spans(project)
    assert apply_chorus_singer(project, spans, target.id) == (0,)
    assert character.ruby.singer_id == target.id


def test_skip_auxiliary_rows_in_apply_scan():
    project, _default = _project("（主）", "（翻译）")
    project.sentences[1].aux_role = "x-translation"
    target = _singer("和声")
    project.singers.append(target)

    spans = detect_project_chorus_spans(project)
    assert apply_chorus_singer(project, spans, target.id) == (0,)
    assert project.sentences[1].characters[1].singer_id == _default.id


def test_default_singer_name_constant():
    assert DEFAULT_CHORUS_SINGER_NAME == "和声"
    assert DEFAULT_CHORUS_BEGIN_CHARS == "（("
    assert DEFAULT_CHORUS_END_CHARS == "）)"
