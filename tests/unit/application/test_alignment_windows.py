"""LRC 锚点分窗协议与 worker 解码测试（契约不变式，无需真模型）。"""

import pytest

from strange_uta_game.backend.application.ai_timing.alignment import (
    AlignmentRequest,
    AlignmentResult,
    AlignmentToken,
    AlignmentValidationError,
    validate_result,
    validate_windows,
    window_commit_ranges,
)
from strange_uta_game.backend.application.ai_timing.planning import (
    AlignWindow,
    plan_windows,
    windows_digest,
)
from strange_uta_game.backend.application.ai_timing.worker.protocol import (
    deserialize_request,
    serialize_request,
)
from strange_uta_game.backend.application.ai_timing.worker.providers import (
    AlignmentProviderError,
    FakeProvider,
    ForcedAlignmentProvider,
    _clip_span_to_commit,
    _commit_frame_bounds,
)


def _tokens(n: int):
    return [
        AlignmentToken(
            index=i,
            text=f"t{i}",
            raw_reading=f"r{i}",
            location=(0, i, 0),
            line_idx=0,
        )
        for i in range(n)
    ]


def _req(tokens=None, windows=None, **options):
    tokens = tokens if tokens is not None else _tokens(4)
    return AlignmentRequest(
        tokens=tokens,
        options=dict(options),
        windows=windows,
    )


class TestValidateWindows:
    def test_empty_ok(self):
        validate_windows([], n_tokens=3)
        validate_windows(None, n_tokens=3)

    def test_full_partition_ok(self):
        validate_windows(
            [
                {"start_ms": 0, "end_ms": 5000, "token_lo": 0, "token_hi": 2},
                {"start_ms": 5000, "end_ms": 10000, "token_lo": 2, "token_hi": 4},
            ],
            n_tokens=4,
            duration_ms=10000,
        )

    def test_reject_gap_in_token_partition(self):
        with pytest.raises(AlignmentValidationError, match="不连续"):
            validate_windows(
                [
                    {"start_ms": 0, "end_ms": 5000, "token_lo": 0, "token_hi": 1},
                    {"start_ms": 5000, "end_ms": 10000, "token_lo": 2, "token_hi": 4},
                ],
                n_tokens=4,
            )

    def test_reject_incomplete_coverage(self):
        with pytest.raises(AlignmentValidationError, match="未覆盖"):
            validate_windows(
                [{"start_ms": 0, "end_ms": 5000, "token_lo": 0, "token_hi": 2}],
                n_tokens=4,
            )

    def test_reject_end_beyond_duration(self):
        with pytest.raises(AlignmentValidationError, match="超出音频时长"):
            validate_windows(
                [{"start_ms": 0, "end_ms": 99999, "token_lo": 0, "token_hi": 1}],
                n_tokens=1,
                duration_ms=1000,
            )

    def test_reject_negative_start(self):
        with pytest.raises(AlignmentValidationError, match="负"):
            validate_windows(
                [{"start_ms": -1, "end_ms": 100, "token_lo": 0, "token_hi": 1}],
                n_tokens=1,
            )

    def test_reject_descending_start(self):
        with pytest.raises(AlignmentValidationError, match="升序"):
            validate_windows(
                [
                    {"start_ms": 5000, "end_ms": 8000, "token_lo": 0, "token_hi": 1},
                    {"start_ms": 4000, "end_ms": 9000, "token_lo": 1, "token_hi": 2},
                ],
                n_tokens=2,
            )

    def test_request_post_init_validates(self):
        with pytest.raises(AlignmentValidationError):
            _req(
                windows=[
                    {"start_ms": 0, "end_ms": 100, "token_lo": 0, "token_hi": 99},
                ]
            )


class TestProtocolWindowsRoundtrip:
    def test_request_roundtrip_with_windows(self):
        windows = [
            {"start_ms": 0, "end_ms": 400, "token_lo": 0, "token_hi": 2},
            {"start_ms": 400, "end_ms": 1000, "token_lo": 2, "token_hi": 4},
        ]
        req = _req(windows=windows)
        payload = serialize_request(req)
        assert payload["windows"] == windows
        back = deserialize_request(payload)
        assert back.windows == windows
        assert [t.index for t in back.tokens] == [0, 1, 2, 3]

    def test_request_roundtrip_without_windows(self):
        req = _req(windows=None)
        payload = serialize_request(req)
        assert payload["windows"] is None
        back = deserialize_request(payload)
        assert back.windows is None


class _NoWindowProvider(ForcedAlignmentProvider):
    provider_id = "no_window"
    supports_windows = False

    def validate_model(self, model_spec):
        return None

    def load(self, model_spec, progress, cancel):
        return None

    def align(self, request, audio_path, progress, cancel):
        if request.windows:
            raise AlignmentProviderError("当前对齐后端不支持分窗")
        from strange_uta_game.backend.application.ai_timing.alignment import (
            AlignmentResult,
            EmissionSpan,
        )

        return AlignmentResult(
            annotation_digest=request.annotation_digest,
            model_id="no_window",
            spans=[
                EmissionSpan(token_index=t.index, start_ms=i * 10, end_ms=(i + 1) * 10)
                for i, t in enumerate(request.tokens)
            ],
        )


class TestProviderWindowPolicy:
    def test_unsupported_backend_raises_chinese_error(self):
        provider = _NoWindowProvider()
        req = _req(
            windows=[
                {"start_ms": 0, "end_ms": 1000, "token_lo": 0, "token_hi": 4},
            ]
        )
        with pytest.raises(AlignmentProviderError, match="不支持分窗"):
            provider.align(req, "x.wav", lambda *a: None, lambda: False)

    def test_fake_provider_windowed_decode_respects_ranges(self):
        provider = FakeProvider()
        windows = [
            {"start_ms": 0, "end_ms": 400, "token_lo": 0, "token_hi": 2},
            {"start_ms": 400, "end_ms": 1000, "token_lo": 2, "token_hi": 4},
        ]
        req = _req(windows=windows, fake_duration_ms=1000)
        result = provider.align(req, "x.wav", lambda *a: None, lambda: False)
        by = {s.token_index: s for s in result.spans}
        assert by[0].start_ms == 0
        assert by[1].end_ms == 400
        assert by[2].start_ms == 400
        assert by[3].end_ms == 1000
        assert result.spans[0].start_ms <= result.spans[1].start_ms

    def test_fake_rejects_illegal_windows(self):
        provider = FakeProvider()
        req = AlignmentRequest(
            tokens=_tokens(2),
            options={"fake_duration_ms": 1000},
            # post_init 已拦非法；再直接压非法结构走 align 内校验
            windows=None,
        )
        req.windows = [
            {"start_ms": 0, "end_ms": 5000, "token_lo": 0, "token_hi": 2},
        ]
        with pytest.raises(AlignmentValidationError):
            provider.align(req, "x.wav", lambda *a: None, lambda: False)


class TestWindowedCtcEquivalence:
    """用假 emission 打桩 _ctc_align_groups，验证分窗切片与偏移逻辑。"""

    def _provider(self):
        from strange_uta_game.backend.application.ai_timing.worker.providers import (
            _TorchProviderBase,
        )

        class _Stub(_TorchProviderBase):
            provider_id = "stub_ctc"

            def validate_model(self, model_spec):
                return None

            def load(self, model_spec, progress, cancel):
                return None

            def align(self, request, audio_path, progress, cancel):
                raise NotImplementedError

        return _Stub()

    def test_single_full_window_equals_full_decode(self, monkeypatch):
        provider = self._provider()

        calls = []

        def fake_full(emission, token_groups, blank):
            calls.append(("full", len(token_groups), getattr(emission, "frames", None)))
            return [(i, i + 1) for i in range(len(token_groups))]

        def fake_sub(emission, token_groups, blank):
            calls.append(("sub", list(token_groups), getattr(emission, "frames", None)))
            # 子窗内返回相对帧
            return [(0, 1) for _ in token_groups]

        # 单窗覆盖整曲应直接走整曲路径
        monkeypatch.setattr(provider, "_ctc_align_groups", fake_full)
        windows = [{"start_ms": 0, "end_ms": 1000, "token_lo": 0, "token_hi": 4}]

        class _E:
            frames = 50

            def size(self, dim):
                return self.frames if dim == 1 else 1

            def cpu(self):
                return self

            def __getitem__(self, item):
                return self

        grouped = provider._ctc_align_groups_windowed(
            _E(), [[1], [2], [3], [4]], blank=0, windows=windows, duration_ms=1000
        )
        assert calls and calls[0][0] == "full"
        assert grouped == [(0, 1), (1, 2), (2, 3), (3, 4)]

    def test_two_windows_slice_and_offset(self, monkeypatch):
        provider = self._provider()

        def fake_sub(emission, token_groups, blank):
            # 窗内 token 数 → 相对帧区间
            n = len(token_groups)
            return [(0, n) for _ in range(n)]

        monkeypatch.setattr(provider, "_ctc_align_groups", fake_sub)

        class _E:
            frames = 100

            def size(self, dim):
                return self.frames if dim == 1 else 1

            def cpu(self):
                return self

            def __getitem__(self, item):
                return self

        windows = [
            {"start_ms": 0, "end_ms": 500, "token_lo": 0, "token_hi": 2},
            {"start_ms": 500, "end_ms": 1000, "token_lo": 2, "token_hi": 4},
        ]
        grouped = provider._ctc_align_groups_windowed(
            _E(), [[1], [2], [3], [4]], blank=0, windows=windows, duration_ms=1000
        )
        # 窗0: frames 0..50, tokens (0,2)/(0,2)+0 → (0,2)/(0,2)
        # 窗1: frames 50..100, tokens (0,2)/(0,2)+50 → (50,52)/(50,52)
        assert grouped[0][0] == 0
        assert grouped[1][0] == 0
        assert grouped[2][0] == 50
        assert grouped[3][0] == 50
        assert grouped[2][1] == 52

    def test_window_without_alignable_tokens_is_left_unaligned(self, monkeypatch):
        """整窗 token 归一化后都为空（如只有「ー」「〜」「♪」或数字的带锚点行）。

        与 MMS_FA 分窗口径一致：该窗跳过、token 留 (-1, -1)，不再把空分组交给
        CTC 对齐而让整次 AI 打轴报「没有可对齐的 token」。
        """
        provider = self._provider()
        calls = []

        def fake_sub(emission, token_groups, blank):
            calls.append(list(token_groups))
            return [(0, 1) for _ in token_groups]

        monkeypatch.setattr(provider, "_ctc_align_groups", fake_sub)

        class _E:
            frames = 100

            def size(self, dim):
                return self.frames if dim == 1 else 1

            def cpu(self):
                return self

            def __getitem__(self, item):
                return self

        windows = [
            {"start_ms": 0, "end_ms": 500, "token_lo": 0, "token_hi": 2},
            {"start_ms": 500, "end_ms": 1000, "token_lo": 2, "token_hi": 4},
        ]
        grouped = provider._ctc_align_groups_windowed(
            _E(), [[1], [2], [], []], blank=0, windows=windows, duration_ms=1000
        )
        assert calls == [[[1], [2]]]
        assert grouped[2:] == [(-1, -1), (-1, -1)]
        assert grouped[0][0] >= 0 and grouped[1][0] >= 0

    def test_overlapping_windows_clamped_to_commit_boundary(self, monkeypatch):
        """规划器真实输出形态：相邻窗音频重叠（搜索边距），span 必须裁到
        重叠区中点（提交边界）以内，拼接后全局单调（P1 回归）。"""
        provider = self._provider()
        calls = []

        def fake_sub(emission, token_groups, blank):
            i = len(calls)
            calls.append(i)
            n = len(token_groups)
            if i == 0:
                # 窗 0：窗内单调、贴近窗尾（末组越过提交边界 130 帧）
                return [(100, 105), (105, 111)]
            # 窗 1：窗内单调、贴近窗头（早于提交边界 130 帧）
            return [(k, k + 1) for k in range(n)]

        monkeypatch.setattr(provider, "_ctc_align_groups", fake_sub)

        class _E:
            frames = 300

            def size(self, dim):
                return self.frames if dim == 1 else 1

            def cpu(self):
                return self

            def __getitem__(self, item):
                return self

        # plan_windows([(0, 2500), (1, 6500)], 15000) 的真实输出：
        # [1000,8000) tokens 0..2 与 [5000,15000) tokens 2..4，
        # 提交边界 = (8000+5000)//2 = 6500ms = 130 帧
        windows = [
            {"start_ms": 1000, "end_ms": 8000, "token_lo": 0, "token_hi": 2},
            {"start_ms": 5000, "end_ms": 15000, "token_lo": 2, "token_hi": 4},
        ]
        grouped = provider._ctc_align_groups_windowed(
            _E(), [[1], [2], [3], [4]], blank=0, windows=windows, duration_ms=15000
        )
        # 窗0 相对 (100,105)/(105,111) + f0=20 → (120,125)/(125,131)
        #   → 裁 hi 130 → (120,125)/(125,130)
        # 窗1 相对 (0,1)/(1,2) + f0=100 → (100,101)/(101,102)
        #   → 抬 lo 130 → (130,130)/(130,130)
        assert grouped == [(120, 125), (125, 130), (130, 130), (130, 130)]
        prev_end = -1
        for s, e in grouped:
            assert s >= prev_end, "分窗拼接后必须全局单调"
            prev_end = e

    def test_span_in_right_search_margin_clamped_to_commit_boundary(self, monkeypatch):
        """P1 回归（用户报告「token N 的起始时间早于前一 token」）：

        真实音频里行锚点略早于实际起唱时，CTC 会把窗口末组**整段**对齐到
        右侧搜索边距（提交上界之后）。旧实现只把终点抬到起点、起点仍留在
        提交范围外，与后窗首 token（紧贴提交边界）拼接后，前窗尾 token 的
        终点压过后窗首 token 的起点，validate_result 拒绝整份结果。修复后
        起点与终点都必须夹回提交范围。
        """
        provider = self._provider()
        calls = []

        def fake_sub(emission, token_groups, blank):
            i = len(calls)
            calls.append(i)
            if i == 0:
                # 窗 0：末组 (52, 58) 整段越过提交上界 50 帧
                return [(45, 48), (52, 58)]
            # 窗 1：首组紧贴提交边界（绝对帧 50）
            return [(10, 14), (14, 17)]

        monkeypatch.setattr(provider, "_ctc_align_groups", fake_sub)

        class _E:
            frames = 100

            def size(self, dim):
                return self.frames if dim == 1 else 1

            def cpu(self):
                return self

            def __getitem__(self, item):
                return self

        windows = [
            {"start_ms": 0, "end_ms": 600, "token_lo": 0, "token_hi": 2},
            {"start_ms": 400, "end_ms": 1000, "token_lo": 2, "token_hi": 4},
        ]
        grouped = provider._ctc_align_groups_windowed(
            _E(), [[1], [2], [3], [4]], blank=0, windows=windows, duration_ms=1000
        )
        # 提交边界 = (600 + 400) // 2 = 500ms = 50 帧：
        # 窗 0 末组被夹到 (50, 50)，窗 1 首组从 50 起
        assert grouped == [(45, 48), (50, 50), (50, 54), (54, 57)]
        prev_end = -1
        for s, e in grouped:
            assert s >= prev_end, "分窗拼接后必须全局单调"
            prev_end = e
        # 端到端：毫秒化后必须通过唯一校验入口（旧实现此处抛「不单调」）
        tokens = [
            AlignmentToken(
                index=i, text=f"t{i}", raw_reading="r", location=(0, i, 0), line_idx=0
            )
            for i in range(4)
        ]
        request = AlignmentRequest(tokens=tokens, windows=windows)
        spans = provider._frames_to_spans(
            request,
            grouped,
            num_frames=100,
            num_samples=1000,
            sample_rate=1000,
            tail_snap=False,
            waveform=None,
        )
        validate_result(
            AlignmentResult(
                schema_version=request.schema_version,
                annotation_digest=request.annotation_digest,
                model_id="stub",
                spans=spans,
            ),
            request,
        )


class TestCommitSpanClipping:
    """提交范围裁剪：整段落在左/右搜索边距里的 span 也必须夹回边界。"""

    def test_right_margin_span_collapses_to_ceiling(self):
        # 旧实现返回 (52, 52)：终点抬到起点，整段留在提交范围外
        assert _clip_span_to_commit(52, 58, 0, 50) == (50, 50)

    def test_left_margin_span_collapses_to_floor(self):
        assert _clip_span_to_commit(0, 3, 50, 100) == (50, 50)

    def test_inside_span_untouched(self):
        assert _clip_span_to_commit(45, 48, 0, 50) == (45, 48)

    def test_straddling_ceiling_clipped(self):
        assert _clip_span_to_commit(45, 80, 0, 50) == (45, 50)

    def test_inverted_input_collapses(self):
        assert _clip_span_to_commit(60, 55, 0, 50) == (50, 50)

    def test_degenerate_commit_range(self):
        assert _clip_span_to_commit(10, 20, 30, 30) == (30, 30)

    def test_commit_frame_bounds_intersect_window(self):
        # 1000ms 音频 → 100 帧；窗口帧 [40, 100)，提交 500..1000ms → [50, 100]
        assert _commit_frame_bounds((500, 1000), 40, 100, 100, 1000) == (50, 100)
        # 提交范围整段早于窗口（取整/极短窗）：收敛为窗口起点，不产生倒挂
        assert _commit_frame_bounds((300, 300), 40, 100, 100, 1000) == (40, 40)


class TestWindowCommitRanges:
    """提交范围仲裁：相邻窗重叠区中点 = 默认对称边距下的下一锚点。"""

    def test_overlap_midpoint_is_boundary(self):
        windows = [
            {"start_ms": 1000, "end_ms": 8000, "token_lo": 0, "token_hi": 2},
            {"start_ms": 5000, "end_ms": 15000, "token_lo": 2, "token_hi": 4},
        ]
        assert window_commit_ranges(windows) == [(1000, 6500), (6500, 15000)]

    def test_touching_windows_unchanged(self):
        windows = [
            {"start_ms": 0, "end_ms": 400, "token_lo": 0, "token_hi": 2},
            {"start_ms": 400, "end_ms": 1000, "token_lo": 2, "token_hi": 4},
        ]
        assert window_commit_ranges(windows) == [(0, 400), (400, 1000)]

    def test_empty_window_skipped_in_pairing(self):
        windows = [
            {"start_ms": 0, "end_ms": 400, "token_lo": 0, "token_hi": 2},
            {"start_ms": 400, "end_ms": 600, "token_lo": 2, "token_hi": 2},
            {"start_ms": 600, "end_ms": 1000, "token_lo": 2, "token_hi": 4},
        ]
        assert window_commit_ranges(windows) == [
            (0, 400),
            None,
            (600, 1000),
        ]

    def test_single_window_keeps_full_range(self):
        windows = [{"start_ms": 0, "end_ms": 9000, "token_lo": 0, "token_hi": 3}]
        assert window_commit_ranges(windows) == [(0, 9000)]

    def test_empty_input(self):
        assert window_commit_ranges([]) == []


class TestWindowedEndToEnd:
    """规划器 → 执行链映射 → provider 解码 → validate_result 全链路。

    PR #130 评审 P1-1：分窗各环节单测全绿，但拼起来重叠窗必炸单调
    校验。以下用例把真实规划输出接上真实映射与（假）解码，任何一环
    回退都会在这里失败。
    """

    @staticmethod
    def _payload(wins, tokens):
        from strange_uta_game.backend.application.ai_timing.service import (
            AiTimingService,
        )

        return AiTimingService._windows_payload(wins, tokens)

    @staticmethod
    def _run(lines, duration_ms, tokens_per_line):
        wins = plan_windows(lines, duration_ms)
        tokens = []
        for line_idx, count in enumerate(tokens_per_line):
            for _ in range(count):
                tokens.append(
                    AlignmentToken(
                        index=len(tokens),
                        text=f"t{len(tokens)}",
                        raw_reading="r",
                        location=(0, len(tokens)),
                        line_idx=line_idx,
                    )
                )
        windows = TestWindowedEndToEnd._payload(
            wins, AlignmentRequest(tokens=tokens)
        )
        req = AlignmentRequest(
            tokens=tokens,
            windows=windows,
            options={"fake_duration_ms": duration_ms},
        )
        result = FakeProvider().align(req, "x.wav", lambda *a: None, lambda: False)
        validate_result(result, req)  # 修复前：token 起点早于前一 token，不单调
        return wins, windows, result

    @pytest.mark.parametrize(
        "lines,duration,per_line",
        [
            # 评审复现数值：窗口 [1000,8000)/[5000,15000)
            ([(0, 2500, None), (1, 6500, None)], 15000, [2, 2]),
            # 三行多 token
            ([(0, 1000, None), (1, 5000, None), (2, 9000, None)], 12000, [2, 1, 3]),
            # 首行无锚点并入首个有锚点组
            ([(0, None, None), (1, 3000, None), (2, 7000, None)], 10000, [1, 2, 2]),
            # 相等锚点降级为无锚点并入前组
            ([(0, 2000, None), (1, 2000, None), (2, 6000, None)], 9000, [1, 1, 1]),
            # 中间行无锚点并入前组
            ([(0, 1000, None), (1, None, None), (2, 5000, None)], 8000, [1, 1, 1]),
        ],
    )
    def test_planner_to_validate_chain_passes(self, lines, duration, per_line):
        wins, windows, result = self._run(lines, duration, per_line)
        assert wins, "有锚点输入必须规划出窗口"
        assert windows
        # span 均落在各自窗口的提交范围内
        ranges = window_commit_ranges(windows)
        for w, rng in zip(windows, ranges):
            for s in result.spans:
                if w["token_lo"] <= s.token_index < w["token_hi"]:
                    assert rng[0] <= s.start_ms <= s.end_ms <= rng[1]

    def test_reviewer_repro_numbers(self):
        """评审给出的确定性失败数值：修复后 token1 不得越过 token2 起点。"""
        wins, windows, result = self._run(
            [(0, 2500, None), (1, 6500, None)], 15000, [2, 2]
        )
        assert [(w["start_ms"], w["end_ms"]) for w in windows] == [
            (1000, 8000),
            (5000, 15000),
        ]
        by = {s.token_index: s for s in result.spans}
        assert by[1].end_ms <= by[2].start_ms


class TestPlanToContractMapping:
    def test_contract_payload_shape(self):
        w = AlignWindow(start_ms=100, end_ms=200, line_lo=0, line_hi=2)
        assert w.to_contract_payload(0, 3) == {
            "start_ms": 100,
            "end_ms": 200,
            "token_lo": 0,
            "token_hi": 3,
        }

    def test_digest_changes_with_anchors(self):
        a = plan_windows([(0, 1000, None), (1, 8000, None)], 20000)
        b = plan_windows([(0, 1000, None), (1, 9000, None)], 20000)
        assert windows_digest(a) != windows_digest(b)
        assert windows_digest([]) == ""

    def test_no_windows_request_is_none(self):
        assert _req().windows is None
