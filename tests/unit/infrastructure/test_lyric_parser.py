"""歌词解析器测试。"""

import pytest
from pathlib import Path
from strange_uta_game.backend.infrastructure.parsers.lyric_parser import (
    TXTParser,
    LRCParser,
    KRAParser,
    LyricParserFactory,
    ParseError,
    parse_to_sentences,
    ParsedLine,
)


class TestTXTParser:
    """测试 TXT 解析器"""

    def test_parse_simple_text(self):
        parser = TXTParser()
        content = "第一行\n第二行\n第三行"
        result = parser.parse(content)

        assert len(result) == 3
        assert result[0].text == "第一行"
        assert result[0].timetags == []

    def test_parse_skip_empty_lines(self):
        parser = TXTParser()
        content = "第一行\n\n第三行"
        result = parser.parse(content)

        assert len(result) == 2

    def test_parse_strip_whitespace(self):
        parser = TXTParser()
        content = "  第一行  \n  第二行  "
        result = parser.parse(content)

        assert result[0].text == "第一行"
        assert result[1].text == "第二行"


class TestLRCParser:
    """测试 LRC 解析器"""

    def test_parse_simple_lrc(self):
        parser = LRCParser()
        content = "[00:10.50]第一行\n[00:15.20]第二行"
        result = parser.parse(content)

        assert len(result) == 2
        assert result[0].text == "第一行"
        assert result[0].timetags == [(0, 10500)]

        assert result[1].text == "第二行"
        assert result[1].timetags == [(0, 15200)]

    def test_parse_skip_metadata(self):
        parser = LRCParser()
        content = "[ti:Title]\n[ar:Artist]\n[00:10.00]歌词"
        result = parser.parse(content)

        assert len(result) == 1
        assert result[0].text == "歌词"

    def test_parse_milliseconds_precision(self):
        parser = LRCParser()
        content = "[00:10.123]歌词"
        result = parser.parse(content)

        assert result[0].timetags == [(0, 10123)]

    def test_parse_start_end_timestamps(self):
        """测试 [start]歌词[end] 格式 — 增强LRC常见格式"""
        parser = LRCParser()
        content = "[00:06.540]一闪一闪亮晶晶[00:09.300]"
        result = parser.parse(content)

        assert len(result) == 1
        assert result[0].text == "一闪一闪亮晶晶"
        assert result[0].timetags == [(0, 6540)]
        # 行尾空标签 → 行末释放点，绑行末字符
        assert result[0].line_end_ts == 9300
        assert result[0].line_end_bind_last is True

    def test_parse_start_end_multi_lines(self):
        """测试多行 [start]歌词[end] 格式"""
        parser = LRCParser()
        content = (
            "[00:06.540]一闪一闪亮晶晶[00:09.300]\n"
            "[00:09.300]满天都是小星星[00:12.120]\n"
            "[00:12.120]挂在天上放光明[00:15.060]"
        )
        result = parser.parse(content)

        assert len(result) == 3
        assert result[0].text == "一闪一闪亮晶晶"
        assert result[0].timetags == [(0, 6540)]
        assert result[0].line_end_ts == 9300
        assert result[1].text == "满天都是小星星"
        assert result[1].timetags == [(0, 9300)]
        assert result[1].line_end_ts == 12120
        assert result[2].text == "挂在天上放光明"
        assert result[2].timetags == [(0, 12120)]
        assert result[2].line_end_ts == 15060

    def test_line_level_lrc_without_end_tag_has_no_line_end(self):
        """标准逐行 LRC（无行尾空标签）不产出 line_end_ts。"""
        parser = LRCParser()
        result = parser.parse("[00:06.540]一闪一闪亮晶晶")

        assert result[0].timetags == [(0, 6540)]
        assert result[0].line_end_ts is None
        assert result[0].line_end_bind_last is False

    def test_end_tag_not_after_start_is_ignored(self):
        """行尾标签不晚于首标签（手写错位）时不产出 line_end_ts。"""
        parser = LRCParser()
        result = parser.parse("[00:09.300]歌词[00:06.540]")

        assert result[0].timetags == [(0, 9300)]
        assert result[0].line_end_ts is None

    def test_line_level_lrc_without_end_tag_no_fabricated_release(self):
        """逐行 LRC 无行尾标签：不凭空伪造 sentence_end_ts（用户反馈 bug）。

        `[00:08.55]目移りしちゃう あっちこっち` 只有行级起始 ts——
        任何字符都不该出现首 ts + 500ms 之类的兜底释放时刻。
        """
        parser = LRCParser()
        parsed = parser.parse("[00:08.55]目移りしちゃう あっちこっち")

        sentences = parse_to_sentences(parsed, "singer_1")
        chars = sentences[0].characters

        assert chars[0].timestamps == [8550]
        for ch in chars:
            assert ch.sentence_end_ts is None, (
                f"{ch.char!r} 不应持有伪造的释放 ts: {ch.sentence_end_ts}"
            )

    def test_line_level_end_tag_binds_to_last_char(self):
        """[start]歌词[end] 链路级：释放 ts 绑到行末字符（非首字符）。"""
        parser = LRCParser()
        parsed = parser.parse("[00:06.540]一闪一闪亮晶晶[00:09.300]")

        sentences = parse_to_sentences(parsed, "singer_1")
        chars = sentences[0].characters

        assert chars[0].sentence_end_ts is None
        assert chars[-1].char == "晶"
        assert chars[-1].is_sentence_end is True
        assert chars[-1].sentence_end_ts == 9300

    def test_word_by_word_release_binds_to_line_end_char(self):
        """逐字变体：行末是无 ts 的全角空格时，释放 ts 也绑行末字符。"""
        parser = LRCParser()
        parsed = parser.parse("[00:00.000]春[00:01.000]日\u3000[00:02.000]")

        assert parsed[0].line_end_bind_last is True

        sentences = parse_to_sentences(parsed, "singer_1")
        chars = sentences[0].characters

        # 行末全角空格承接释放 ts，而不是链尾的「日」
        assert chars[-1].char == "\u3000"
        assert chars[-1].is_sentence_end is True
        assert chars[-1].sentence_end_ts == 2000
        assert chars[1].sentence_end_ts is None

    def test_enhanced_lrc_release_binds_to_line_end_char(self):
        """增强型变体：行尾释放同样绑行末字符。"""
        parser = LRCParser()
        parsed = parser.parse("[00:00.000]<00:00.000>春<00:01.000>日\u3000<00:02.000>")

        assert parsed[0].line_end_bind_last is True

        sentences = parse_to_sentences(parsed, "singer_1")
        chars = sentences[0].characters

        assert chars[-1].char == "\u3000"
        assert chars[-1].is_sentence_end is True
        assert chars[-1].sentence_end_ts == 2000

    def test_parse_colon_separator(self):
        """测试冒号分隔的时间标签 [mm:ss:cc]"""
        parser = LRCParser()
        content = "[00:06:54]一闪一闪[00:09:30]"
        result = parser.parse(content)

        assert len(result) == 1
        assert result[0].text == "一闪一闪"
        assert result[0].timetags == [(0, 6540)]

    def test_word_by_word_preserves_leading_full_width_space_alignment(self):
        parser = LRCParser()
        content = "[00:00.000]\u3000[00:01.000]春[00:02.000]"

        result = parser.parse(content)

        assert len(result) == 1
        assert result[0].text == "\u3000春"
        assert result[0].timetags == [(1, 1000)]
        assert result[0].line_end_ts == 2000

    def test_word_by_word_trailing_full_width_space_keeps_release_timestamp(self):
        parser = LRCParser()
        content = "[00:00.000]春[00:01.000]日[00:02.000]\u3000"

        result = parser.parse(content)

        assert len(result) == 1
        assert result[0].text == "春日"
        assert result[0].timetags == [(0, 0), (1, 1000)]
        assert result[0].line_end_ts == 2000

    def test_enhanced_lrc_preserves_full_width_space_and_alignment(self):
        parser = LRCParser()
        content = "[00:00.000]<00:00.000>\u3000春<00:01.000>\u3000<00:02.000>日<00:03.000>"

        result = parser.parse(content)

        assert len(result) == 1
        assert result[0].text == "\u3000春\u3000日"
        assert result[0].timetags == [(1, 0), (3, 2000)]
        assert result[0].line_end_ts == 3000

    def test_enhanced_lrc_trailing_full_width_space_keeps_release_timestamp(self):
        parser = LRCParser()
        content = "[00:00.000]<00:00.000>春<00:01.000>日<00:02.000>\u3000"

        result = parser.parse(content)

        assert len(result) == 1
        assert result[0].text == "春日"
        assert result[0].timetags == [(0, 0), (1, 1000)]
        assert result[0].line_end_ts == 2000


class TestLyricParserFactory:
    """测试解析器工厂"""

    def test_get_txt_parser(self):
        parser = LyricParserFactory.get_parser("test.txt")
        assert isinstance(parser, TXTParser)

    def test_get_lrc_parser(self):
        parser = LyricParserFactory.get_parser("test.lrc")
        assert isinstance(parser, LRCParser)

    def test_get_kra_parser(self):
        parser = LyricParserFactory.get_parser("test.kra")
        assert isinstance(parser, KRAParser)

    def test_unsupported_format_raises_error(self):
        with pytest.raises(ParseError):
            LyricParserFactory.get_parser("test.mp3")


class TestSRTParser:
    """SRT 解析器：行尾时间戳 → line_end_ts（绑行末字符）"""

    def _parse(self, content):
        from strange_uta_game.backend.infrastructure.parsers.srt_parser import (
            SRTParser,
        )

        return SRTParser().parse(content)

    def test_end_timestamp_loaded_as_line_end(self):
        content = (
            "1\n"
            "00:00:02,257 --> 00:00:04,783\n"
            "As I'm still here alive\n"
        )
        result = self._parse(content)

        assert len(result) == 1
        assert result[0].text == "As I'm still here alive"
        assert result[0].timetags == [(0, 2257)]
        assert result[0].line_end_ts == 4783
        assert result[0].line_end_bind_last is True

    def test_end_before_start_is_ignored(self):
        """手写错位（End <= Start）不产出 line_end_ts。"""
        content = "1\n00:00:05,000 --> 00:00:04,000\n歌词\n"
        result = self._parse(content)

        assert result[0].timetags == [(0, 5000)]
        assert result[0].line_end_ts is None

    def test_musical_note_line_keeps_timing(self):
        content = "1\n00:00:27,836 --> 00:00:42,678\n♫\n"
        result = self._parse(content)

        assert result[0].text == "♫"
        assert result[0].timetags == [(0, 27836)]
        assert result[0].line_end_ts == 42678

    def test_comma_or_dot_millis(self):
        content = "1\n00:00:01.500 --> 00:00:02,500\nx\n"
        result = self._parse(content)

        assert result[0].timetags == [(0, 1500)]
        assert result[0].line_end_ts == 2500


class TestParseToSentences:
    """测试转换为 Sentence"""

    def test_convert_with_timetags(self):
        parsed_lines = [
            ParsedLine(text="测试", timetags=[(0, 1000)]),
        ]

        sentences = parse_to_sentences(parsed_lines, "singer_1")

        assert len(sentences) == 1
        assert sentences[0].text == "测试"

    def test_line_end_bind_last_binds_to_last_char(self):
        """SRT/无 \\k ASS 等行级格式：line_end_ts 绑行末字符（非首字符）。"""
        parsed = ParsedLine(
            text="いつか",
            timetags=[(0, 1000)],
            line_end_ts=2500,
            line_end_bind_last=True,
        )
        sentences = parse_to_sentences([parsed], "singer_1")
        chars = sentences[0].characters

        # 行末「か」持有停顿点 ts；首字只持有起始 ts
        assert chars[0].sentence_end_ts is None
        tail = chars[-1]
        assert tail.is_sentence_end is True
        assert tail.sentence_end_ts == 2500

    def test_line_end_default_binds_to_chain_tail(self):
        """默认（\\k 链格式）：沿 linked 链绑连词组尾字符，锚字不残留。"""
        parsed = ParsedLine(
            text="大冒険",
            timetags=[(0, 7000)],
            line_end_ts=8000,
            ruby_map={0: (["だいぼうけん"], 3)},
        )
        sentences = parse_to_sentences([parsed], "singer_1")
        chars = sentences[0].characters

        assert chars[0].is_sentence_end is False
        assert chars[2].is_sentence_end is True
        assert chars[2].sentence_end_ts == 8000

    def test_utaten_flag_distributes_dict_split_per_kanji(self):
        # 字典命中（一字一音干净对应）：世界/せかい → 世=せ, 界=かい。
        # 两字应独立成词（linked_to_next=False），编辑器按单字 ruby 显示，
        # 等同于用户手动按 F3 拆词后的状态。
        parsed = ParsedLine(text="世界", timetags=[], ruby_map={0: (["せかい"], 2)})
        sentences = parse_to_sentences([parsed], "singer_1", utaten_format=True)
        chars = sentences[0].characters
        assert chars[0].ruby is not None and chars[0].ruby.text == "せ"
        assert chars[1].ruby is not None and chars[1].ruby.text == "かい"
        assert chars[0].linked_to_next is False
        assert chars[1].linked_to_next is False

    def test_utaten_flag_distributes_ateji_evenly(self):
        # 当て字（字典拆不开）：新時代/はじまり → 均分 2+1+1，且必须连词
        # 保持块完整性（每字单独读其分到的假名片段没有语义）。
        parsed = ParsedLine(text="新時代", timetags=[], ruby_map={0: (["はじまり"], 3)})
        sentences = parse_to_sentences([parsed], "singer_1", utaten_format=True)
        chars = sentences[0].characters
        assert chars[0].ruby is not None and chars[0].ruby.text == "はじ"
        assert chars[1].ruby is not None and chars[1].ruby.text == "ま"
        assert chars[2].ruby is not None and chars[2].ruby.text == "り"
        assert chars[0].linked_to_next is True
        assert chars[1].linked_to_next is True
        assert chars[2].linked_to_next is False

    def test_utaten_flag_off_preserves_legacy_block_ruby(self):
        # 不带 utaten_format=True 时维持旧的"整段挂在 ch0、块内 linked"行为，
        # ASS roundtrip 等路径依赖此契约，不能被新分支波及。
        parsed = ParsedLine(text="国道", timetags=[], ruby_map={0: (["こくどう"], 2)})
        sentences = parse_to_sentences([parsed], "singer_1")
        chars = sentences[0].characters
        assert chars[0].ruby is not None and chars[0].ruby.text == "こくどう"
        assert chars[1].ruby is None
        assert chars[0].linked_to_next is True
        assert chars[1].linked_to_next is False


class TestSetUtatenCharRuby:
    """_set_utaten_char_ruby：cc 必须跟注音段自身的 mora 数，而非参考句 cc。"""

    def test_cc_follows_segment_mora_not_reference(self):
        # 回归：当て字场景下 reference（对原文跑分析器）的 cc 比 utaten 注音段的
        # mora 数大时，旧实现用 reference.check_count 当目标拍数，set_check_count
        # 会用停顿符把不足的拍补齐，导致字符上凭空多出占位符（rubyparts != cc 失配）。
        from strange_uta_game.frontend.editor.timing.lyric_loader import (
            _set_utaten_char_ruby,
        )
        from strange_uta_game.backend.domain import Character
        from strange_uta_game.backend.domain.models import get_ruby_pause_char

        # 新時代→はじまり：utaten 给「新」的注音段只有 1 mora「は」，
        # 而分析器对原文「新」给出 2 mora（しん），reference.check_count=2。
        ch = Character(char="新")
        reference = Character(char="新", check_count=2)
        _set_utaten_char_ruby(ch, "は", reference)

        assert ch.ruby is not None
        # cc 跟注音段 mora 数（1），不被 reference 的 2 撑大
        assert ch.check_count == 1
        # 不变式：parts 段数 == cc，且没有凭空补出的停顿符
        assert len(ch.ruby.parts) == ch.check_count
        pause = get_ruby_pause_char()
        assert all(p.text != pause for p in ch.ruby.parts)
        assert ch.ruby.text == "は"

    def test_multi_mora_segment_keeps_all_moras(self):
        # 注音段本身 2 mora「きょ」+「う」→ きょう（2 mora），reference 缺失时
        # 也应按段自身 mora 数切，cc=2。
        from strange_uta_game.frontend.editor.timing.lyric_loader import (
            _set_utaten_char_ruby,
        )
        from strange_uta_game.backend.domain import Character

        ch = Character(char="今")
        _set_utaten_char_ruby(ch, "きょう", None)

        assert ch.ruby is not None
        assert ch.check_count == len(ch.ruby.parts) == 2
        assert ch.ruby.text == "きょう"


class TestApplyRubyEntries:
    """测试 @Ruby 注音应用（含位置范围消歧）"""

    def _make_sentence(self, text: str, timestamps: list) -> "Sentence":
        """创建带时间戳的句子"""
        from strange_uta_game.backend.domain import Sentence

        sentence = Sentence.from_text(text, "singer_1")
        for i, ts in enumerate(timestamps):
            if ts is not None and i < len(sentence.characters):
                sentence.characters[i].add_timestamp(ts)
        return sentence

    def test_multi_char_ruby_is_one_connective_word(self):
        """多字 @Ruby 块=单一连词：块内全部相邻字 linked_to_next=True，
        即使块内后字在 body 有独立 ts（如 アドベンチャー 的 ア/ド/ベ/チ 各有 ts）。

        这是 round-trip 关键：导出器按 linked_to_next 切段，若按「后字有 ts
        就断链」会把一个连词拆成 ア/ド/ベン/チャー 四条 @RubyN。
        同时块内**无独立 body ts 的 follower（ン/ャ/ー）必须 cc=0、ruby=None**，
        读音并入前一个 timed unit（ベ='ven'、チ='ture'）。
        """
        from strange_uta_game.backend.infrastructure.parsers.lyric_parser import (
            _apply_ruby_entries,
            NicokaraRubyEntry,
        )

        # ア ド ベ ン チ ャ ー —— ア/ド/ベ/チ 有 body ts，ン/ャ/ー 无
        s = self._make_sentence(
            "アドベンチャー", [10000, 10200, 10490, None, 10770, None, None]
        )
        _apply_ruby_entries(
            s,
            [NicokaraRubyEntry(
                kanji="アドベンチャー",
                reading="a[00:00:20]d[00:00:49]ven[00:00:77]ture",
            )],
        )
        chars = s.characters
        # 块内 0..5 全部 link，块尾 ー(6) 不 link
        assert [c.linked_to_next for c in chars] == [
            True, True, True, True, True, True, False
        ]
        # timed unit 承载读音
        assert "".join(p.text for p in chars[0].ruby.parts) == "a"
        assert "".join(p.text for p in chars[1].ruby.parts) == "d"
        assert "".join(p.text for p in chars[2].ruby.parts) == "ven"
        assert "".join(p.text for p in chars[4].ruby.parts) == "ture"
        # follower：cc=0、无 ruby
        for fi in (3, 5, 6):
            assert chars[fi].check_count == 0, f"follower {fi} 应 cc=0"
            assert chars[fi].ruby is None, f"follower {fi} 应无 ruby"

    def test_consecutive_reading_timestamps_yield_placeholder_parts(self):
        """读音中连续时间戳（す[ts][ts]）的空拍解析为占位符（停顿符）part。

        禁止空串——空串 part 曾被存档加载等防御性过滤静默丢弃，造成
        check_count 与 parts 数失配；禁止空格——空格读音是实义字符。
        """
        from strange_uta_game.backend.infrastructure.parsers.lyric_parser import (
            _apply_ruby_entries,
            NicokaraRubyEntry,
        )

        s = self._make_sentence("寿し", [10000, 11000])
        _apply_ruby_entries(
            s,
            [NicokaraRubyEntry(
                kanji="寿",
                reading="す[00:00:15][00:00:30]",
            )],
        )
        ch = s.characters[0]
        assert ch.ruby is not None
        assert [p.text for p in ch.ruby.parts] == ["す", "^", "^"]
        # 不变式：cc 与 parts 数一致
        assert ch.check_count == len(ch.ruby.parts) == 3

    def test_multi_kanji_ruby_links_even_with_per_char_ts(self):
        """两汉字各有独立 body ts 时仍是连词（世界=せ/か/い）。

        旧规则会因「界 有独立 ts」断链，导致导出成两条 @Ruby（世 + 界）。
        """
        from strange_uta_game.backend.infrastructure.parsers.lyric_parser import (
            _apply_ruby_entries,
            NicokaraRubyEntry,
        )

        s = self._make_sentence("世界", [10000, 10410])
        _apply_ruby_entries(
            s, [NicokaraRubyEntry(kanji="世界", reading="せ[00:00:21]か[00:00:41]い")]
        )
        assert s.characters[0].linked_to_next is True
        assert s.characters[1].linked_to_next is False
        # 两字都是 timed unit，各自承载读音
        assert s.characters[0].ruby is not None
        assert s.characters[1].ruby is not None

    def test_same_kanji_different_readings_across_sentences(self):
        """同一词组在不同句子有不同读音时，应按位置范围正确匹配"""
        from strange_uta_game.backend.infrastructure.parsers.lyric_parser import (
            _apply_ruby_entries,
            NicokaraRubyEntry,
        )

        # 句子1: 言葉は (言→こと, ts=1000)
        s1 = self._make_sentence("言葉は", [1000, 1300, 1500])
        s1.characters[0].check_count = 2
        s1.characters[0].add_timestamp(1000, checkpoint_idx=0)
        s1.characters[0].add_timestamp(1163, checkpoint_idx=1)

        # 句子2: 言う (言→い, ts=5000)
        s2 = self._make_sentence("言う", [5000, 5200])

        # @Ruby 条目: 言有两个不同读音，需要位置范围
        entries = [
            NicokaraRubyEntry(
                kanji="言", reading="こ[00:00:16]と", positions=["", "[00:05:00]"]
            ),
            NicokaraRubyEntry(
                kanji="言", reading="い", positions=["[00:05:00]"]
            ),
        ]

        _apply_ruby_entries(s1, entries)
        _apply_ruby_entries(s2, entries)

        # 句子1 的 言 应该是 こと
        assert s1.characters[0].ruby is not None
        ruby_text_1 = "".join(p.text for p in s1.characters[0].ruby.parts)
        assert ruby_text_1 == "こと"

        # 句子2 的 言 应该是 い
        assert s2.characters[0].ruby is not None
        ruby_text_2 = "".join(p.text for p in s2.characters[0].ruby.parts)
        assert ruby_text_2 == "い"

    def test_no_position_later_entry_overrides_earlier(self):
        """SHINTA 2025 规格：同 kanji 多个 @RubyN 条目均无 position 时，
        后到的覆盖先到的（N 大者覆盖 N 小者），所有出现统一取最后一个 reading。

        这取代了 RhythmicaLyrics 历史的「第 N 条 → 第 N 次出现」顺序分配行为。
        """
        from strange_uta_game.backend.infrastructure.parsers.lyric_parser import (
            _apply_ruby_entries,
            NicokaraRubyEntry,
        )

        s = self._make_sentence("嫌い嫌い", [1000, 2000, 3000, 4000])

        entries = [
            NicokaraRubyEntry(kanji="嫌", reading="きら"),
            NicokaraRubyEntry(kanji="嫌", reading="いや"),
        ]

        _apply_ruby_entries(s, entries)

        # 两个「嫌」均被第二个 entry 覆盖为 いや（规格合规）
        ruby1 = "".join(p.text for p in s.characters[0].ruby.parts)
        assert ruby1 == "いや"
        ruby2 = "".join(p.text for p in s.characters[2].ruby.parts)
        assert ruby2 == "いや"

    # ---- SHINTA 2025 规格附加测试 ----------------------------------------

    def test_position_range_inclusive_upper_bound_G(self):
        """差异表 G：适用区间右端点是闭合的 (`char_ms <= pos_end_ms` 通过)。

        char ts 恰好等于 pos_end 时，旧逻辑（>=）会判断失败、跳过这次出现；
        新逻辑应当落到 ruby。
        """
        from strange_uta_game.backend.infrastructure.parsers.lyric_parser import (
            _apply_ruby_entries,
            NicokaraRubyEntry,
        )

        # 「嫌」位于 ts=3000，区间 [1000, 3000] 闭合上端必须命中
        s = self._make_sentence("嫌い", [3000, 3300])
        entries = [
            NicokaraRubyEntry(
                kanji="嫌",
                reading="いや",
                positions=["[00:01:00]", "[00:03:00]"],
            ),
        ]
        _apply_ruby_entries(s, entries)

        assert s.characters[0].ruby is not None, "上端闭合区间应命中"
        ruby_text = "".join(p.text for p in s.characters[0].ruby.parts)
        assert ruby_text == "いや"

    def test_position_range_inclusive_lower_bound_G(self):
        """差异表 G：适用区间左端点闭合 (`pos_start_ms <= char_ms` 通过)。"""
        from strange_uta_game.backend.infrastructure.parsers.lyric_parser import (
            _apply_ruby_entries,
            NicokaraRubyEntry,
        )

        s = self._make_sentence("嫌い", [1000, 1300])
        entries = [
            NicokaraRubyEntry(
                kanji="嫌",
                reading="いや",
                positions=["[00:01:00]", "[00:03:00]"],
            ),
        ]
        _apply_ruby_entries(s, entries)

        assert s.characters[0].ruby is not None
        ruby_text = "".join(p.text for p in s.characters[0].ruby.parts)
        assert ruby_text == "いや"

    def test_empty_reading_clears_existing_ruby_I(self):
        """差异表 I：`@RubyN=漢字,,...`（reading 为空）应清除区间内的 ruby。"""
        from strange_uta_game.backend.infrastructure.parsers.lyric_parser import (
            _apply_ruby_entries,
            NicokaraRubyEntry,
        )

        s = self._make_sentence("嫌い", [1000, 1300])

        # 第一遍：给「嫌」附 ruby
        _apply_ruby_entries(
            s, [NicokaraRubyEntry(kanji="嫌", reading="いや")]
        )
        assert s.characters[0].ruby is not None

        # 第二遍：reading="" 清除
        _apply_ruby_entries(
            s, [NicokaraRubyEntry(kanji="嫌", reading="")]
        )
        assert s.characters[0].ruby is None
        assert s.characters[0].linked_to_next is False

    def test_empty_reading_resets_linked_to_next_I(self):
        """差异表 I：清除多字 ruby 时同步重置 linked_to_next，
        防止历史连字残留导致后续渲染异常。

        构造：「葉」无独立 ts（只有「言」「は」有 ts），第一次应用 ruby
        会让「言」linked_to_next=True；reading="" 清除后必须复位。
        """
        from strange_uta_game.backend.infrastructure.parsers.lyric_parser import (
            _apply_ruby_entries,
            NicokaraRubyEntry,
        )

        # 「葉」对应 ts=None，让首字 linked_to_next 第一遍能设为 True
        s = self._make_sentence("言葉は", [1000, None, 1600])
        _apply_ruby_entries(
            s, [NicokaraRubyEntry(kanji="言葉", reading="ことば")]
        )
        # 前置断言：首字应 link 到下一字
        assert s.characters[0].linked_to_next is True

        # 清除 → 必须把 linked_to_next 也复位
        _apply_ruby_entries(
            s, [NicokaraRubyEntry(kanji="言葉", reading="")]
        )
        assert s.characters[0].ruby is None
        assert s.characters[1].ruby is None
        assert s.characters[0].linked_to_next is False


class TestNicokaraBodyModel:
    """Nicokara body 逐字事实的解析（cc / 停顿点 / 行尾 / 前导空格），不依赖 @Ruby。"""

    def _sents(self, content: str):
        from strange_uta_game.backend.infrastructure.parsers.lyric_parser import (
            NicokaraParser,
            nicokara_result_to_sentences,
        )

        result = NicokaraParser().parse(content)
        return nicokara_result_to_sentences(result, {}, "singer_1")

    def test_pure_kana_follower_cc_zero_line_end_not_sentence_end(self):
        """连读 follower（无独立 ts 的纯假名，如 ちゃ 的 ゃ）：cc=0；
        行末无释放 ts 时，末字是行尾(is_line_end) 但不是停顿点(is_sentence_end)。"""
        content = "[00:00:21]く[00:00:40]ちゃ\n"
        s = self._sents(content)[0]
        assert s.text == "くちゃ"
        ch_chi = s.characters[1]  # ち：有起始 ts
        ch_ya = s.characters[2]   # ゃ：follower
        assert ch_chi.check_count == 1 and ch_chi.timestamps == [400]
        assert ch_ya.check_count == 0
        assert ch_ya.timestamps == []
        assert ch_ya.is_line_end is True      # 行尾（结构事实）
        assert ch_ya.is_sentence_end is False  # 非停顿点（文件无释放 ts）
        assert ch_ya.sentence_end_ts is None

    def test_english_word_followers_cc_zero(self):
        """英文词中间/结尾字母（how 的 o/w、many 的 a/n/y）：follower cc=0。"""
        content = "[00:00:75]how [00:00:98]many?\n"
        s = self._sents(content)[0]
        ccs = [c.check_count for c in s.characters]
        # h o w ' ' m a n y ?
        assert ccs == [1, 0, 0, 0, 1, 0, 0, 0, 0]
        assert s.characters[-1].is_line_end is True
        assert s.characters[-1].is_sentence_end is False

    def test_leading_space_keeps_timestamp_alignment(self):
        """行首空格：保留为 cc=0 的字符，且其后字符的时间戳不被整行左移一格。"""
        content = " [00:00:50]い[00:00:73]つ\n"
        s = self._sents(content)[0]
        assert s.text == " いつ"
        assert s.characters[0].char == " "
        assert s.characters[0].timestamps == []      # 空格不抢时间戳
        assert s.characters[0].check_count == 0
        assert s.characters[1].char == "い"
        assert s.characters[1].timestamps == [500]  # い 拿到自己的 ts，未左移
        assert s.characters[2].char == "つ"
        assert s.characters[2].timestamps == [730]

    def test_trailing_blank_lines_before_tags_not_body(self):
        """正文与尾部 @ 标签之间、以及文件末尾的空行不应被解析为正文空行。"""
        content = (
            "[00:00:21]あ[00:00:40]\n"
            "\n"
            "\n"
            "@Emoji=【sv1】,x.png\n"
            "@Ruby1=愛,あい\n"
        )
        sents = self._sents(content)
        assert len(sents) == 1
        assert sents[0].text == "あ"

    def test_inter_verse_blank_line_preserved(self):
        """verse 之间的空行（后面还有正文）仍保留为空 Sentence。"""
        content = (
            "[00:00:21]あ[00:00:40]\n"
            "\n"
            "[00:01:21]い[00:01:40]\n"
            "\n"
            "@Ruby1=愛,あい\n"
        )
        sents = self._sents(content)
        assert [s.text for s in sents] == ["あ", "", "い"]

    def test_line_end_release_sets_sentence_end(self):
        """行末有释放 ts 时，末字应为停顿点并携带释放时间戳。"""
        content = "[00:00:21]あ[00:00:40]い[00:00:60]\n"
        s = self._sents(content)[0]
        last = s.characters[-1]
        assert last.is_line_end is True
        assert last.is_sentence_end is True
        assert last.sentence_end_ts == 600


class TestKirakaraConfigBlock:
    """Kirakara/KRL 头部 config 块不得混入歌词。"""

    _CONTENT = (
        "config {\n"
        '    "fontSize": 64,\n'
        '    "fontFamily": "Noto Sans JP",\n'
        "}\n"
        "\n"
        "@Ruby=忘,わ[00:00:20]す,[00:14:74],[00:15:38]\n"
        "\n"
        "[00:14:74]忘[00:15:38]れ\n"
    )

    def test_config_block_stripped_from_body(self):
        """头部 config 渲染配置块不是歌词，不得解析成正文行。"""
        from strange_uta_game.backend.infrastructure.parsers.lyric_parser import (
            NicokaraParser,
        )

        result = NicokaraParser().parse(self._CONTENT)
        assert [line.text for line in result.lines] == ["忘れ"]


class TestKirakaraUnnumberedRuby:
    """Kirakara/KRL 的无编号 `@Ruby=` 条目（条目靠位置时间戳消歧）。"""

    _CONTENT = (
        "config {\n"
        '    "fontSize": 64,\n'
        "}\n"
        "\n"
        "@Ruby=忘,わ[00:00:20]す,[00:14:74],[00:15:38]\n"
        "\n"
        "[00:14:74]忘[00:15:38]れ\n"
    )

    def test_is_nicokara_format_accepts_unnumbered_ruby(self):
        from strange_uta_game.backend.infrastructure.parsers.lyric_parser import (
            NicokaraParser,
        )

        assert NicokaraParser.is_nicokara_format(self._CONTENT)

    def test_unnumbered_ruby_applied_with_mora_timing(self):
        """无编号 @Ruby= 必须解析，并还原读音内嵌的相对时间戳为第二拍。"""
        from strange_uta_game.backend.infrastructure.parsers.lyric_parser import (
            NicokaraParser,
            nicokara_result_to_sentences,
        )

        result = NicokaraParser().parse(self._CONTENT)
        assert len(result.ruby_entries) == 1
        sentences = nicokara_result_to_sentences(result, {}, "singer_1")
        ch = sentences[0].characters[0]
        assert ch.char == "忘"
        assert ch.check_count == 2
        assert ch.timestamps == [14740, 14940]
        assert [p.text for p in ch.ruby.parts] == ["わ", "す"]
        assert ch.is_fully_timed


class TestNicokaraParserSpecCompliance:
    """SHINTA 2025 规格诊断 warning 测试（差异表 A / H）。"""

    def test_loose_minute_segment_emits_warning_A(self, caplog):
        """差异表 A：分钟段非 2 位（如 `[0:01:00]`）应 emit warning。"""
        from strange_uta_game.backend.infrastructure.parsers.lyric_parser import (
            NicokaraParser,
        )
        import logging

        # 单字符分钟段 `[0:` 触发宽松违规
        content = "[0:01:00]【sv1】テスト\n"
        with caplog.at_level(
            logging.WARNING,
            logger="strange_uta_game.backend.infrastructure.parsers.lyric_parser",
        ):
            NicokaraParser().parse(content)

        msgs = [r.message for r in caplog.records if "非规格 ts" in r.message]
        assert msgs, f"应包含非规格 ts 警告, 实际记录: {caplog.records}"

    def test_strict_minute_segment_no_warning_A(self, caplog):
        """差异表 A：合规 `[MM:SS:CC]` 不应触发 ts 警告。"""
        from strange_uta_game.backend.infrastructure.parsers.lyric_parser import (
            NicokaraParser,
        )
        import logging

        content = "[00:01:00]【sv1】テスト\n"
        with caplog.at_level(
            logging.WARNING,
            logger="strange_uta_game.backend.infrastructure.parsers.lyric_parser",
        ):
            NicokaraParser().parse(content)

        ts_warnings = [
            r.message for r in caplog.records if "非规格 ts" in r.message
        ]
        assert ts_warnings == []

    def test_ruby_index_gap_emits_warning_H(self, caplog):
        """差异表 H：@RubyN 编号跳号（1,3）应 emit warning。"""
        from strange_uta_game.backend.infrastructure.parsers.lyric_parser import (
            NicokaraParser,
        )
        import logging

        content = (
            "[00:01:00]【sv1】嫌い\n"
            "@Ruby1=嫌,いや\n"
            "@Ruby3=い,い\n"  # 跳号：缺 Ruby2
        )
        with caplog.at_level(
            logging.WARNING,
            logger="strange_uta_game.backend.infrastructure.parsers.lyric_parser",
        ):
            NicokaraParser().parse(content)

        msgs = [r.message for r in caplog.records if "@RubyN 编号违规" in r.message]
        assert msgs, f"应包含 @RubyN 编号违规警告, 实际: {caplog.records}"

    def test_ruby_index_duplicate_emits_warning_H(self, caplog):
        """差异表 H：@RubyN 编号重复（1,1）应 emit warning。"""
        from strange_uta_game.backend.infrastructure.parsers.lyric_parser import (
            NicokaraParser,
        )
        import logging

        content = (
            "[00:01:00]【sv1】嫌い\n"
            "@Ruby1=嫌,いや\n"
            "@Ruby1=い,い\n"
        )
        with caplog.at_level(
            logging.WARNING,
            logger="strange_uta_game.backend.infrastructure.parsers.lyric_parser",
        ):
            NicokaraParser().parse(content)

        msgs = [r.message for r in caplog.records if "@RubyN 编号违规" in r.message]
        assert msgs

    def test_ruby_index_sequential_no_warning_H(self, caplog):
        """差异表 H：合规 @Ruby1, @Ruby2 不应触发编号警告。"""
        from strange_uta_game.backend.infrastructure.parsers.lyric_parser import (
            NicokaraParser,
        )
        import logging

        content = (
            "[00:01:00]【sv1】嫌い\n"
            "@Ruby1=嫌,いや\n"
            "@Ruby2=い,い\n"
        )
        with caplog.at_level(
            logging.WARNING,
            logger="strange_uta_game.backend.infrastructure.parsers.lyric_parser",
        ):
            NicokaraParser().parse(content)

        ruby_warnings = [
            r.message for r in caplog.records if "@RubyN 编号违规" in r.message
        ]
        assert ruby_warnings == []


class TestNicokaraTagsRoundTrip:
    def test_import_save_reopen_and_export(self, tmp_path):
        """整首导入后，标准标签、自定义标签和多行分色随工程保存并导出。"""
        from strange_uta_game.backend.application import ProjectImportService
        from strange_uta_game.backend.domain import Project
        from strange_uta_game.backend.infrastructure.exporters.nicokara_exporter import (
            NicokaraWithRubyExporter,
        )
        from strange_uta_game.backend.infrastructure.persistence.sug_io import SugProjectParser
        from strange_uta_game.frontend.editor.timing.lyric_loader import parse_lyric_content

        project = Project(nicokara_tags={"title": "旧曲", "custom": ["@OldTag=1"]})
        labels = [
            "@Title=曲名", "@Artist=歌手", "@Album=专辑", "@TaggingBy=作者",
            "@SilencemSec=500", "@Offset=-250", "@HeadOffset=+120", "@FooBar=baz",
            "@Emoji=【甲】,a.png", "@Emoji=【乙】,b.png",
        ]
        content = "\n".join(["[00:00:10]【sv1】あ[00:00:20]", *labels])
        rows, _, singers, metadata = parse_lyric_content(
            content, project.get_default_singer().id, project.singers
        )
        assert ProjectImportService.apply_parsed_lyrics(project, rows, singers, metadata)

        saved = str(tmp_path / "song.sug")
        SugProjectParser.save(project, saved)
        reopened = SugProjectParser.load(saved)
        assert reopened.nicokara_tags == {
            "title": "曲名", "artist": "歌手", "album": "专辑", "tagging_by": "作者",
            "silence_ms": 500, "offset": -250, "head_offset": 120,
            "custom": labels[7:],
        }
        output = tmp_path / "song.lrc"
        NicokaraWithRubyExporter().export(reopened, str(output))
        lines = output.read_text(encoding="utf-8-sig").splitlines()
        assert set(labels) <= set(lines)
        assert "@OldTag=1" not in lines

class TestLRCWordLevelImport:
    """词级（word by word）逐词 LRC 导入：整行字符不得丢失。

    卡拉 OK 逐词 LRC / 酷狗 KRC / QQ YRC 转换产物的常见形态——每个词
    各带一个时间标签。旧实现用「标签间隙 ≤ 2 字符」判定逐字格式，词级
    标签的间隙 5～10 字符被误判为逐行，中间标签之后的文本被整段丢弃，
    只留最后一个词。现在按「标签后带文本」判定，且每个标签只给该段
    首个非空白字符落轴。
    """

    def test_german_word_level_keeps_all_chars(self):
        parser = LRCParser()
        result = parser.parse(
            "[00:01.00]Wir [00:01.50]im [00:01.90]fernen "
            "[00:02.80]Vaterland [00:04.30]geboren"
        )

        assert len(result) == 1
        assert result[0].text == "Wir im fernen Vaterland geboren"
        assert len(result[0].text) == 31
        # 轴落在每个词的首个字符（词内其余字母无轴）
        assert result[0].timetags == [
            (0, 1000),   # W
            (4, 1500),   # i
            (7, 1900),   # f
            (14, 2800),  # V
            (24, 4300),  # g
        ]

    def test_english_word_level_keeps_all_chars(self):
        parser = LRCParser()
        result = parser.parse("[00:12.34]Apple [00:12.74]is [00:13.04]red")

        assert len(result) == 1
        assert result[0].text == "Apple is red"
        assert len(result[0].text) == 12
        assert result[0].timetags == [(0, 12340), (6, 12740), (9, 13040)]

    def test_character_level_unchanged(self):
        """逐字格式（每段 1 字）行为不变：轴落在每个单字上。"""
        parser = LRCParser()
        result = parser.parse("[00:01.00]春[00:01.50]日[00:01.90]影")

        assert result[0].text == "春日影"
        assert result[0].timetags == [(0, 1000), (1, 1500), (2, 1900)]

    def test_word_level_does_not_ramp_within_word(self):
        """段内多字符不补轴、不按 10ms 递推（旧实现会铺满整词）。"""
        parser = LRCParser()
        result = parser.parse("[00:01.00]日本[00:02.00]語[00:03.00]歌")

        assert result[0].text == "日本語歌"
        # 日=1000（本无轴）、語=2000、歌=3000
        assert result[0].timetags == [(0, 1000), (2, 2000), (3, 3000)]

    def test_word_level_with_trailing_release_tag(self):
        parser = LRCParser()
        result = parser.parse("[00:01.00]春[00:01.50]日[00:01.90]影[00:02.50]")

        assert result[0].text == "春日影"
        assert result[0].timetags == [(0, 1000), (1, 1500), (2, 1900)]
        assert result[0].line_end_ts == 2500
        assert result[0].line_end_bind_last is True

    def test_word_export_round_trip_preserves_all_chars(self, tmp_path):
        """SUG 自己的逐字 LRC 导出→重新导入不得丢字（同一根因）。"""
        from strange_uta_game.backend.domain import Project, Sentence
        from strange_uta_game.backend.infrastructure.exporters.lrc_exporter import (
            LRCWordExporter,
        )

        project = Project()
        singer_id = project.singers[0].id
        sentence = Sentence.from_text("Hello beautiful world", singer_id)
        for ch, ts in zip(
            sentence.characters,
            [1000, 1500, 1900, 2400, 2800, 3300, 3800, 4200, 4600, 5000,
             5400, 5800, 6200, 6600, 7000, 7400, 7800, 8200, 8600, 9000, 9400],
        ):
            ch.add_timestamp(ts)
        project.add_sentence(sentence)

        out_path = str(tmp_path / "word.lrc")
        LRCWordExporter().export(project, out_path)
        content = Path(out_path).read_text(encoding="utf-8")

        parsed = [p for p in LRCParser().parse(content) if p.text]
        assert len(parsed) == 1
        assert parsed[0].text == "Hello beautiful world"


class TestLRCRepeatLinesE2:
    """E2：一行 ≥3 个时间标签不再被误判逐字格式，重复段按 LRC 惯例展开。"""

    def test_repeat_line_expands_to_multiple_lines(self):
        parser = LRCParser()
        result = parser.parse("[00:10.00][00:20.00][00:30.00]春よ来い")

        assert len(result) == 3
        assert [p.timetags for p in result] == [
            [(0, 10000)], [(0, 20000)], [(0, 30000)],
        ]
        assert all(p.text == "春よ来い" for p in result)

    def test_two_adjacent_tags_expand_too(self):
        parser = LRCParser()
        result = parser.parse("[00:10.00][00:20.00]ラララ")

        assert len(result) == 2
        assert [p.timetags for p in result] == [[(0, 10000)], [(0, 20000)]]

    def test_word_by_word_still_detected_by_gap_length(self):
        """标签间都是短文本 → 仍按逐字格式解析。"""
        parser = LRCParser()
        result = parser.parse("[00:00.000]春[00:01.086]日[00:01.629]影[00:02.500]")

        assert len(result) == 1
        assert result[0].text == "春日影"
        assert result[0].timetags == [(0, 0), (1, 1086), (2, 1629)]
        assert result[0].line_end_ts == 2500

    def test_long_gap_is_not_word_by_word(self):
        """纯相邻标签 + 长尾文本 → 不按逐字格式，仍是重复段展开。"""
        parser = LRCParser()
        result = parser.parse("[00:10.00][00:20.00][00:30.00]春よ来い遠き日々よ")

        # 不误判逐字：文本不出现 10ms 伪增量时间戳
        assert len(result) == 3
        assert all(p.timetags == [(0, ts)] for p, ts in zip(result, [10000, 20000, 30000]))


class TestLRCOffsetE13:
    """E13：[offset:±ms] 元数据整体平移时间轴。"""

    def test_positive_offset_shifts_earlier(self):
        # LRC 常见约定：正值 = 歌词提前显示（时间戳前移）
        parser = LRCParser()
        result = parser.parse("[00:02.500]あ\n[offset:1000]")

        assert result[0].timetags == [(0, 1500)]

    def test_negative_offset_shifts_later(self):
        parser = LRCParser()
        result = parser.parse("[offset:-500]\n[00:06.540]一闪一闪亮晶晶[00:09.300]")

        assert result[0].timetags == [(0, 7040)]
        assert result[0].line_end_ts == 9800

    def test_offset_clamped_at_zero(self):
        parser = LRCParser()
        result = parser.parse("[offset:10000]\n[00:00.500]あ")

        assert result[0].timetags == [(0, 0)]


class TestTXTPunctuationRegexE10:
    """E10：字符类里 \s 曾写成双反斜杠，单字符行 "s" 被当标点跳过。"""

    def test_single_letter_line_kept(self):
        parser = TXTParser()
        result = parser.parse("s")
        assert len(result) == 1
        assert result[0].text == "s"

    def test_single_letter_line_lrc_kept(self):
        parser = LRCParser()
        result = parser.parse("s")
        assert len(result) == 1

    def test_whitespace_only_line_still_skipped(self):
        parser = TXTParser()
        assert parser.parse("  \t ") == []


class TestNicokaraRubyEntryCommaF11:
    """F11（Nicokara 解析侧）：位置字段从右往左消费，
    読み/位置自带逗号时不再被盲目 split(",") 拆坏。"""

    def _parser(self):
        from strange_uta_game.backend.infrastructure.parsers.lyric_parser import (
            NicokaraParser,
        )

        return NicokaraParser()

    def test_reading_with_trailing_timestamp_positions(self):
        entry = self._parser()._parse_ruby_entry("奪,う[00:00:22]ば,[00:00:30],[00:00:40]")
        assert entry is not None
        assert entry.kanji == "奪"
        assert entry.reading == "う[00:00:22]ば"
        assert entry.positions == ["[00:00:30]", "[00:00:40]"]

    def test_empty_position_fields(self):
        entry = self._parser()._parse_ruby_entry("者,しゃ,,[00:27:01]")
        assert entry is not None
        assert entry.reading == "しゃ"
        assert entry.positions == ["", "[00:27:01]"]

    def test_no_positions(self):
        entry = self._parser()._parse_ruby_entry("押,お")
        assert entry is not None
        assert entry.positions == []


class TestParseFileEncodingFallbackE1:
    """E1：parse_file 经公共 decode_lyric_bytes 走完整回退链。"""

    def test_gbk_lrc_file(self, tmp_path):
        # 简体中文歌词（GBK 字节序列不是合法 cp932）→ 回退链落到 gb18030
        p = tmp_path / "song.lrc"
        p.write_bytes("[00:01.00]从此我不能\n[00:02.00]听见你的温柔\n".encode("gbk"))

        from strange_uta_game.backend.infrastructure.parsers.lyric_parser import (
            LRCParser,
        )

        lines = LRCParser().parse_file(str(p))
        assert [l.text for l in lines] == ["从此我不能", "听见你的温柔"]

    def test_utf8_bom_lrc_file(self, tmp_path):
        p = tmp_path / "song.lrc"
        p.write_bytes("\ufeff[00:01.00]あ\n".encode("utf-8"))

        from strange_uta_game.backend.infrastructure.parsers.lyric_parser import (
            LRCParser,
        )

        lines = LRCParser().parse_file(str(p))
        assert lines[0].text == "あ"

    def test_undecodable_file_raises_parse_error(self, tmp_path):
        p = tmp_path / "song.lrc"
        p.write_bytes(b"\x81\x00\x81\x01")

        from strange_uta_game.backend.infrastructure.parsers.lyric_parser import (
            LRCParser,
        )

        with pytest.raises(ParseError):
            LRCParser().parse_file(str(p))
