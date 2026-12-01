"""AI 打轴阶段 C：worker 协议、provider 与进程生命周期测试。

使用 fake provider 通过真实子进程验证：协议编解码、进度回调、
正常执行、协作取消（含二次确认后的丢弃语义边界——进程退出）、
崩溃隔离与超时终止。真实模型（wav2vec2 / MMS_FA）烟测为手动/定期
项（§12.3），不在本文件范围。
"""

import threading
import time
from pathlib import Path

import pytest

from strange_uta_game.backend.application import AlignmentRequest
from strange_uta_game.backend.application.ai_timing.alignment import AlignmentToken
from strange_uta_game.backend.application.ai_timing.worker import (
    AlignmentWorkerCancelled,
    AlignmentWorkerClient,
    AlignmentWorkerError,
    AlignmentWorkerTimeout,
    decode_message,
    deserialize_request,
    encode_message,
    normalize_latn_text,
    serialize_request,
)
from strange_uta_game.backend.application.ai_timing.worker.protocol import (
    WorkerProtocolError,
    deserialize_result,
    serialize_result,
)

_FAKE_MODEL = {"provider": "fake"}


def _fake_request(n_tokens: int = 4, **options) -> AlignmentRequest:
    tokens = [
        AlignmentToken(
            index=i,
            text=f"to{k}",
            raw_reading=f"と{k}",
            location=(0, i, 0),
            line_idx=0,
        )
        for i, k in enumerate(range(n_tokens))
    ]
    return AlignmentRequest(
        annotation_digest="digest-test",
        tokens=tokens,
        options=dict(options),
    )


class TestProtocol:
    """JSON Lines 协议编解码与请求/结果序列化 roundtrip。"""

    def test_request_roundtrip(self):
        request = _fake_request()
        payload = serialize_request(request)
        restored = deserialize_request(payload)
        assert restored.annotation_digest == request.annotation_digest
        assert [t.location for t in restored.tokens] == [
            t.location for t in request.tokens
        ]
        assert [t.text for t in restored.tokens] == [t.text for t in request.tokens]

    def test_result_roundtrip(self):
        from strange_uta_game.backend.application.ai_timing.alignment import (
            AlignmentResult,
            EmissionSpan,
        )

        result = AlignmentResult(
            annotation_digest="d",
            model_id="fake",
            spans=[EmissionSpan(0, 0, 100, 0.9), EmissionSpan(1, 100, 250, 0.8)],
        )
        restored = deserialize_result(serialize_result(result))
        assert restored.spans[1].token_index == 1
        assert restored.spans[1].start_ms == 100
        assert abs(restored.spans[1].score - 0.8) < 1e-6

    def test_message_encode_decode(self):
        line = encode_message({"type": "progress", "percent": 50, "message": "中文"})
        assert decode_message(line)["message"] == "中文"

    def test_localized_worker_error_preserves_arguments_and_original(self, monkeypatch):
        """worker 没有 Qt；主进程在收到完整模板后才翻译，并保留模型名。"""
        from strange_uta_game.backend.application.ai_timing import wire_text

        source = "加载对齐模型 {model}"
        model = "我的{模型}"
        monkeypatch.setattr(wire_text, "ui_text", lambda text: text)
        error = ValueError(wire_text.worker_text(source, model=model))
        packet = decode_message(encode_message(wire_text.encode_worker_message(
            {"type": "error", "message": error}
        )))
        assert packet["message"] == "加载对齐模型 我的{模型}"
        monkeypatch.setattr(
            wire_text, "ui_text", lambda text: "モデル {model} を読込中" if text == source else text
        )
        assert wire_text.render_worker_message(packet) == "モデル 我的{模型} を読込中"
        # 老 worker 只发送 message，文件名和诊断原样保留。
        assert wire_text.render_worker_message({"message": model}) == model

    def test_invalid_json_rejected(self):
        with pytest.raises(WorkerProtocolError):
            decode_message("not-json")

    def test_missing_type_rejected(self):
        with pytest.raises(WorkerProtocolError):
            decode_message('{"a": 1}')

    def test_bad_request_payload_rejected(self):
        with pytest.raises(WorkerProtocolError):
            deserialize_request({"tokens": [{"index": "x"}]})


class TestNormalizeLatn:
    """yohane 口径的 Latn 转写归一化。"""

    def test_lowercase_and_apostrophe(self):
        assert normalize_latn_text("KyO'") == "kyo'"
        assert normalize_latn_text("’") == "'"

    def test_non_latn_replaced_by_space(self):
        # 注：声调剥离在阶段 B build_alignment_tokens 已完成，provider 层
        # 的归一化只是防御性兜底——带调字符在此被替换为空格属预期行为
        assert normalize_latn_text("あa") == "a"
        assert normalize_latn_text("nǐ hǎo") == "n h o"
        assert normalize_latn_text("ni hao") == "ni hao"

    def test_collapse_spaces(self):
        assert normalize_latn_text("  a   b  ") == "a b"

    def test_empty(self):
        assert normalize_latn_text("🎵") == ""
        assert normalize_latn_text("ー") == ""


class TestWorkerProcessLifecycle:
    """真实子进程：fake provider 驱动的全链路。"""

    def test_run_success_with_progress(self, tmp_path):
        request = _fake_request(n_tokens=4, fake_duration_ms=800)
        progress_events = []
        with AlignmentWorkerClient() as client:
            result = client.run(
                request,
                audio_path=str(tmp_path / "vocal.wav"),
                model_spec=_FAKE_MODEL,
                on_progress=lambda s, p, m: progress_events.append((s, p, m)),
            )
        assert result.annotation_digest == "digest-test"
        assert result.model_id == "fake"
        assert len(result.spans) == 4
        # 均分区间：0/200/400/600
        starts = [s.start_ms for s in result.spans]
        assert starts == [0, 200, 400, 600]
        assert starts == sorted(starts)
        # 进度回调覆盖 load 与 align 两个阶段
        stages = {s for s, _, _ in progress_events}
        assert "load" in stages and "align" in stages
        assert max(p for _, p, _ in progress_events) == 100

    def test_cooperative_cancel_from_another_thread(self, tmp_path):
        request = _fake_request(n_tokens=50, fake_duration_ms=5000, fake_delay_ms=60)
        client = AlignmentWorkerClient()
        outcomes = {}

        def _run():
            try:
                client.run(request, audio_path=str(tmp_path / "v.wav"), model_spec=_FAKE_MODEL)
                outcomes["status"] = "done"
            except AlignmentWorkerCancelled:
                outcomes["status"] = "cancelled"
            except Exception as exc:  # noqa: BLE001
                outcomes["status"] = f"error: {exc}"

        thread = threading.Thread(target=_run)
        thread.start()
        time.sleep(1.0)  # 让对齐进行到一半
        client.cancel()
        thread.join(timeout=15)
        client.close()

        assert outcomes.get("status") == "cancelled"
        # 进程无残留
        assert client._proc is None or client._proc.poll() is not None

    def test_provider_crash_isolated_as_error(self, tmp_path):
        request = _fake_request()
        with AlignmentWorkerClient() as client:
            with pytest.raises(AlignmentWorkerError, match="测试崩溃"):
                client.run(
                    request,
                    audio_path=str(tmp_path / "v.wav"),
                    model_spec={"provider": "fake", "fake_crash": True},
                )

    def test_process_death_converted_to_error(self, tmp_path):
        """worker 进程直接死亡（os._exit）→ 中文错误，宿主不崩。"""
        request = _fake_request()
        with AlignmentWorkerClient() as client:
            with pytest.raises(AlignmentWorkerError):
                client.run(
                    request,
                    audio_path=str(tmp_path / "v.wav"),
                    model_spec={"provider": "fake", "fake_crash_process": True},
                    timeout_s=30,
                )

    def test_timeout_kills_worker(self, tmp_path):
        """停滞超时：align 循环静默（无 progress 变化）→ 阈值内击杀。"""
        request = _fake_request(
            n_tokens=100, fake_duration_ms=100000, fake_delay_ms=100,
            fake_progress_mode="silent",
        )
        with AlignmentWorkerClient() as client:
            with pytest.raises(AlignmentWorkerTimeout):
                client.run(
                    request,
                    audio_path=str(tmp_path / "v.wav"),
                    model_spec=_FAKE_MODEL,
                    timeout_s=2.0,
                )

    def test_progress_change_prevents_timeout(self, tmp_path):
        """停滞看门狗（progress 探针）：总时长超过阈值但 progress 持续
        变化的任务不被超时——慢机器长任务只要在推进就放行。"""
        # 30 token × 150ms ≈ 4.5s 总时长，阈值 1.5s；每 token 发变化的
        # progress（默认 normal 模式）→ 不应触发 AlignmentWorkerTimeout
        request = _fake_request(
            n_tokens=30, fake_duration_ms=30000, fake_delay_ms=150,
        )
        with AlignmentWorkerClient() as client:
            result = client.run(
                request,
                audio_path=str(tmp_path / "v.wav"),
                model_spec=_FAKE_MODEL,
                timeout_s=1.5,
            )
        assert result.spans, "正常完成，未被停滞看门狗误杀"

    def test_static_progress_spam_still_times_out(self, tmp_path):
        """progress 重复同一内容不算变化：刷屏式假进度仍按停滞超时击杀。"""
        request = _fake_request(
            n_tokens=100, fake_duration_ms=100000, fake_delay_ms=100,
            fake_progress_mode="static",
        )
        with AlignmentWorkerClient() as client:
            with pytest.raises(AlignmentWorkerTimeout):
                client.run(
                    request,
                    audio_path=str(tmp_path / "v.wav"),
                    model_spec=_FAKE_MODEL,
                    timeout_s=2.0,
                )

    def test_unknown_provider_rejected(self, tmp_path):
        request = _fake_request()
        with AlignmentWorkerClient() as client:
            with pytest.raises(AlignmentWorkerError, match="未知的对齐 provider"):
                client.run(
                    request,
                    audio_path=str(tmp_path / "v.wav"),
                    model_spec={"provider": "nonexistent"},
                )

    def test_missing_audio_path_rejected(self):
        request = _fake_request()
        with AlignmentWorkerClient() as client:
            with pytest.raises(AlignmentWorkerError, match="音频"):
                client.run(request, audio_path="", model_spec=_FAKE_MODEL)


class TestProviderRegistry:
    """provider 注册与环境变量强制 fake。"""

    def test_env_forces_fake_provider(self, monkeypatch):
        monkeypatch.setenv("SUG_AITIMING_FAKE_PROVIDER", "1")
        from strange_uta_game.backend.application.ai_timing.worker.providers import (
            FakeProvider,
            create_provider,
        )

        assert isinstance(create_provider({"provider": "wav2vec2"}), FakeProvider)

    def test_default_provider_is_wav2vec2(self):
        from strange_uta_game.backend.application.ai_timing.worker.providers import (
            Wav2Vec2LatnProvider,
            create_provider,
        )

        assert isinstance(create_provider({}), Wav2Vec2LatnProvider)

    def test_missing_runtime_converted_to_chinese_error(self, monkeypatch):
        """模拟无 PyTorch：load 应转换为中文错误而非 ImportError。

        sys.modules 中置 None 可使 ``import torch`` 抛 ImportError，
        测试因此不依赖本机是否真实安装 PyTorch（与 _fake_venv 的
        ``sys.modules`` 注入手法一致）。
        """
        from strange_uta_game.backend.application.ai_timing.worker.providers import (
            AlignmentProviderError,
            Wav2Vec2LatnProvider,
            create_provider,
        )

        provider = create_provider({"provider": "wav2vec2"})
        import sys as _sys

        monkeypatch.setitem(_sys.modules, "torch", None)
        with pytest.raises(AlignmentProviderError, match="对齐运行环境"):
            provider.load(
                {"provider": "wav2vec2"},
                lambda p, m: None,
                lambda: False,
            )


class TestLayerProgressForward:
    """推理真实进度：encoder 层 forward hook（fake 层对象，不依赖 torch）。

    FA-Kara / yohane 的推理是一次整段 forward、无任何中间进度；我们用
    层完成时刻观察进度，计算与输出保持逐位一致。
    """

    def _fake_layers(self, n: int):
        class _Handle:
            def __init__(self, layer, cb):
                self._layer, self._cb = layer, cb

            def remove(self):
                self._layer.hooks.remove(self._cb)

        class _Layer:
            def __init__(self):
                self.hooks = []

            def register_forward_hook(self, cb):
                self.hooks.append(cb)
                return _Handle(self, cb)

        return [_Layer() for _ in range(n)]

    def test_find_encoder_layers_hf_and_torchaudio_shapes(self):
        from strange_uta_game.backend.application.ai_timing.worker.providers import (
            _find_encoder_layers,
        )

        class _NS:
            pass

        hf = _NS()
        hf.wav2vec2 = _NS()
        hf.wav2vec2.encoder = _NS()
        hf.wav2vec2.encoder.layers = self._fake_layers(3)
        assert len(_find_encoder_layers(hf)) == 3

        ta = _NS()
        ta.encoder = _NS()
        ta.encoder.layers = self._fake_layers(2)
        assert len(_find_encoder_layers(ta)) == 2

        # 结构不可识别 → 空列表（退化为无层进度）
        assert _find_encoder_layers(object()) == []

    def test_layer_progress_emitted_per_layer(self):
        from strange_uta_game.backend.application.ai_timing.worker.providers import (
            Wav2Vec2LatnProvider,
        )

        provider = Wav2Vec2LatnProvider()
        layers = self._fake_layers(4)

        class _NS:
            pass

        root = _NS()
        root.wav2vec2 = _NS()
        root.wav2vec2.encoder = _NS()
        root.wav2vec2.encoder.layers = layers
        provider._model = root

        events = []

        def _forward():
            for layer in layers:
                for cb in list(layer.hooks):
                    cb(layer, None, None)
            return "emission"

        result = provider._forward_with_layer_progress(
            _forward, lambda p, m: events.append((p, m)), lo=66, hi=84
        )
        assert result == "emission"
        # 66 + int(18 * k / 4)
        assert [p for p, _ in events] == [70, 75, 79, 84]
        assert all("编码器层" in m for _, m in events)
        assert "4/4" in events[-1][1]
        # forward 结束后 hooks 全部移除，重复 forward 不会重复累计
        assert all(not layer.hooks for layer in layers)

    def test_forward_exception_still_removes_hooks(self):
        from strange_uta_game.backend.application.ai_timing.worker.providers import (
            Wav2Vec2LatnProvider,
        )

        provider = Wav2Vec2LatnProvider()
        layers = self._fake_layers(2)

        class _NS:
            pass

        root = _NS()
        root.wav2vec2 = _NS()
        root.wav2vec2.encoder = _NS()
        root.wav2vec2.encoder.layers = layers
        provider._model = root

        def _boom():
            raise RuntimeError("推理失败")

        with pytest.raises(RuntimeError, match="推理失败"):
            provider._forward_with_layer_progress(_boom, lambda p, m: None)
        assert all(not layer.hooks for layer in layers)

    def test_find_layers_torchaudio_modern_shape(self):
        """新版 torchaudio（MMS_FA 包装器）：model.encoder.transformer.layers。"""
        from strange_uta_game.backend.application.ai_timing.worker.providers import (
            _find_encoder_layers,
        )

        class _NS:
            pass

        layers = self._fake_layers(24)
        root = _NS()  # _Wav2Vec2Model 包装器（真实模型有 named_modules）
        root.named_modules = lambda: [
            ("model.encoder.transformer.layers", layers)
        ]
        assert _find_encoder_layers(root) == layers

    def test_resolve_device_pref_priority(self):
        from strange_uta_game.backend.application.ai_timing.worker.providers import (
            resolve_device_pref,
        )

        # auto：CUDA > MPS > CPU
        assert resolve_device_pref("auto", True, True) == "cuda"
        assert resolve_device_pref("auto", False, True) == "mps"
        assert resolve_device_pref("auto", False, False) == "cpu"
        # 显式偏好原样（不可用回退由 _select_device 处理）
        assert resolve_device_pref("mps", True, False) == "mps"
        assert resolve_device_pref("cuda", False, False) == "cuda"

    def test_no_layer_structure_degrades_silently(self):
        from strange_uta_game.backend.application.ai_timing.worker.providers import (
            Wav2Vec2LatnProvider,
        )

        provider = Wav2Vec2LatnProvider()
        provider._model = object()  # 无 encoder.layers
        events = []
        result = provider._forward_with_layer_progress(
            lambda: 1, lambda p, m: events.append((p, m))
        )
        assert result == 1
        assert events == []  # 只保留外层阶段消息，不报层进度


class TestChunkedForward:
    def test_default_chunk_is_30_seconds(self):
        from strange_uta_game.backend.application.ai_timing.worker.providers import (
            Wav2Vec2LatnProvider,
            MmsFaProvider,
        )

        assert Wav2Vec2LatnProvider.FORWARD_CHUNK_SECONDS == 30
        assert MmsFaProvider.FORWARD_CHUNK_SECONDS == 30
        assert Wav2Vec2LatnProvider.FORWARD_CONTEXT_SECONDS == 3
        assert MmsFaProvider.FORWARD_CONTEXT_SECONDS == 3

    def test_long_audio_bounds_forward_and_preserves_order(self, monkeypatch):
        import numpy as np
        from strange_uta_game.backend.application.ai_timing.worker.providers import (
            Wav2Vec2LatnProvider,
        )

        class Tensor:
            def __init__(self, data):
                self.data = np.asarray(data)

            def size(self, axis):
                return self.data.shape[axis]

            def __getitem__(self, key):
                return Tensor(self.data[key])

            def detach(self):
                return self

            def cpu(self):
                return self

        provider = Wav2Vec2LatnProvider()
        provider.FORWARD_CHUNK_SECONDS = 2
        provider.FORWARD_CONTEXT_SECONDS = 0.2
        monkeypatch.setattr(
            provider, "_import_torch",
            lambda: type("Torch", (), {"cat": staticmethod(
                lambda parts, dim: Tensor(np.concatenate(
                    [p.data for p in parts], axis=dim
                ))
            )})(),
        )
        seen = []
        progress = []
        waveform = Tensor(np.arange(53).reshape(1, 53))

        def forward(part):
            seen.append(part.size(1))
            # 一个样本一个 emission 帧，便于验证去重与偏移。
            return Tensor(part.data.copy())

        result = provider._forward_audio_chunks(
            waveform, 10, forward,
            lambda pct, msg: progress.append(pct), lambda: False,
        )
        assert len(seen) == 3
        assert max(seen) <= 24  # 20 样本主体 + 两侧各 2 样本
        np.testing.assert_array_equal(result.data, waveform.data)
        assert progress == sorted(progress)
        assert progress[-1] == 84

    def test_cancel_before_next_chunk(self, monkeypatch):
        import numpy as np
        import pytest
        from strange_uta_game.backend.application.ai_timing.worker.providers import (
            AlignmentCancelledError,
            Wav2Vec2LatnProvider,
        )

        class Tensor:
            def __init__(self, data):
                self.data = data

            def size(self, axis):
                return self.data.shape[axis]

            def __getitem__(self, key):
                return Tensor(self.data[key])

            def detach(self):
                return self

            def cpu(self):
                return self

        provider = Wav2Vec2LatnProvider()
        provider.FORWARD_CHUNK_SECONDS = 2
        provider.FORWARD_CONTEXT_SECONDS = 0
        monkeypatch.setattr(provider, "_import_torch", lambda: object())
        calls = []

        def forward(part):
            calls.append(1)
            return part

        with pytest.raises(AlignmentCancelledError):
            provider._forward_audio_chunks(
                Tensor(np.zeros((1, 50))), 10, forward,
                lambda *_: None, lambda: bool(calls),
            )
        assert len(calls) == 1


class TestTailSilenceCriterion:
    """尾音静音判据：相对整轨平均功率的比例（fake 波形，不依赖 torch）。

    帧能量直接由 fake 波形构造（每帧 320 个幅度 sqrt(E) 的样本），
    20ms/帧（16kHz × 320 样本），与真实 emission 帧率一致。
    """

    SPF = 320  # samples per frame
    SR = 16000

    def _wave(self, energies):
        import numpy as np

        samples = []
        for e in energies:
            amp = float(e) ** 0.5
            samples.extend([amp] * self.SPF)

        arr = np.array(samples, dtype="float32")

        class _W:
            def detach(self):
                return self

            def cpu(self):
                return self

            def numpy(self):
                return arr

        return _W()

    def _spans(self, groups, energies, **kw):
        from strange_uta_game.backend.application.ai_timing.alignment import (
            AlignmentRequest,
            AlignmentToken,
        )
        from strange_uta_game.backend.application.ai_timing.worker.providers import (
            Wav2Vec2LatnProvider,
        )

        tokens = [
            AlignmentToken(
                index=i, text=f"t{i}", raw_reading=f"t{i}", location=(0, i, 0)
            )
            for i in range(len(groups))
        ]
        request = AlignmentRequest(
            tokens=tokens, options={"tail_snap": True}
        )
        provider = Wav2Vec2LatnProvider()
        num_frames = len(energies)
        return provider._frames_to_spans(
            request,
            groups,
            num_frames=num_frames,
            num_samples=num_frames * self.SPF,
            sample_rate=self.SR,
            tail_snap=True,
            waveform=self._wave(energies),
            **kw,
        )

    def test_tail_capped_at_silence_before_next_token(self):
        """跨长间奏的尾音裁到静音边界，而不是延伸到下一 token 起点。"""
        # 帧 0-14 有声、15-39 静音；token0 的 CTC 终点在第 10 帧，
        # 下一 token 第 30 帧才起 —— 旧逻辑会把尾音拉到 600ms
        energies = [1.0] * 15 + [0.0] * 25
        spans = self._spans([(0, 10), (30, 32)], energies)
        # 静音从第 15 帧起持续 ≥4 帧 → 边界=15 帧=300ms
        assert spans[0].end_ms == 300
        assert spans[1].end_ms == 32 * 20  # 末 token 已在静音内，不延长

    def test_last_token_tail_extends_to_silence(self):
        """末个 token 被 CTC 截断的真实尾音延伸到静音边界。"""
        # 帧 0-25 有声、26-39 静音；token 终点第 24 帧 → 延伸到 26 帧
        energies = [1.0] * 26 + [0.0] * 14
        spans = self._spans([(0, 10), (12, 20), (22, 24)], energies)
        assert spans[2].end_ms == 26 * 20
        # 中间 token 之间全程有声：吸附下一起点但回退 20ms，
        # 不与下一 token 起点完全重合
        assert spans[1].end_ms == 21 * 20

    def test_no_waveform_falls_back_to_snap_backoff(self):
        """无波形（旧调用路径）：吸附下一起点但回退 20ms。"""
        from strange_uta_game.backend.application.ai_timing.alignment import (
            AlignmentRequest,
            AlignmentToken,
        )
        from strange_uta_game.backend.application.ai_timing.worker.providers import (
            Wav2Vec2LatnProvider,
        )

        tokens = [
            AlignmentToken(
                index=i, text=f"t{i}", raw_reading=f"t{i}", location=(0, i, 0)
            )
            for i in range(2)
        ]
        spans = Wav2Vec2LatnProvider()._frames_to_spans(
            AlignmentRequest(tokens=tokens, options={"tail_snap": True}),
            [(0, 10), (30, 32)],
            num_frames=40,
            num_samples=40 * self.SPF,
            sample_rate=self.SR,
            tail_snap=True,
            waveform=None,
        )
        # 吸附到下一 token 起点前 20ms（29 帧 = 580ms）
        assert spans[0].end_ms == 30 * 20 - 20

    def test_model_tail_priority_only_trims_line_end_in_silence(self):
        """MMS 行尾只裁掉模型已覆盖的持续静音，不延长词内或行尾。"""
        from strange_uta_game.backend.application.ai_timing.alignment import (
            AlignmentRequest, AlignmentToken,
        )
        from strange_uta_game.backend.application.ai_timing.worker.providers import (
            Wav2Vec2LatnProvider,
        )

        tokens = [
            AlignmentToken(i, f"t{i}", f"t{i}", (line, i, 0), line_idx=line)
            for i, line in enumerate((0, 0, 1))
        ]
        energies = [1.0] * 10 + [0.0] * 10 + [1.0] * 10
        provider = Wav2Vec2LatnProvider()
        kwargs = dict(
            groups=[(0, 5), (6, 15), (22, 25)],
            num_frames=30, num_samples=30 * self.SPF, sample_rate=self.SR,
            tail_snap=True, waveform=self._wave(energies),
        )
        corrected = provider._frames_to_spans(
            AlignmentRequest(tokens=tokens, options={"tail_correct": 3}), **kwargs
        )
        assert [s.end_ms for s in corrected] == [100, 200, 500]
        raw = provider._frames_to_spans(
            AlignmentRequest(tokens=tokens, options={"tail_correct": 0}), **kwargs
        )
        assert [s.end_ms for s in raw] == [100, 300, 500]

    def test_model_tail_not_extended_or_cut_without_trailing_silence(self):
        from strange_uta_game.backend.application.ai_timing.alignment import (
            AlignmentRequest, AlignmentToken,
        )
        from strange_uta_game.backend.application.ai_timing.worker.providers import (
            Wav2Vec2LatnProvider,
        )

        token = AlignmentToken(0, "t", "t", (0, 0, 0))
        request = AlignmentRequest(tokens=[token], options={"tail_correct": 3})
        provider = Wav2Vec2LatnProvider()
        for energies, raw_end in (
            ([1.0] * 15 + [0.0] * 15, 10),  # 模型已在静音前结束
            ([1.0] * 10 + [0.0] * 2 + [1.0] * 18, 15),  # 短低谷后仍发声
        ):
            spans = provider._frames_to_spans(
                request, [(0, raw_end)], num_frames=30,
                num_samples=30 * self.SPF, sample_rate=self.SR,
                tail_snap=True, waveform=self._wave(energies),
            )
            assert spans[0].end_ms == raw_end * 20

    def test_tail_candidate_searches_backward_from_model_end(self):
        from strange_uta_game.backend.application.ai_timing.worker.providers import (
            _trailing_silence_boundary,
        )

        energies = [1.0] * 8 + [0.0] * 6 + [1.0] * 3 + [0.0] * 5
        # 从 end=22 往前只找到紧邻的 5 帧静音，不越过 14-16 的再发声。
        assert _trailing_silence_boundary(energies, 0.1, 0, 22) == 17
        # 终点仍在发声区时不跳过发声去找更早的静音。
        assert _trailing_silence_boundary(energies, 0.1, 0, 17) == 17

    def test_separation_residual_still_clamps(self):
        """真实电平回归：有声占少数、间奏是分离残留（0.04~0.1×有声）
        且缓慢衰减时也要裁得住。

        旧基线用全轨均值：均值被大量静音/残留帧拉低，0.1×均值阈值
        低于残留电平——静音永远找不到，尾音几乎总是一路延续到下一
        字起点（停顿点/停顿符前的字尤甚）。v3 固定比例 0.15×P75 下
        边界在第 15 帧；v4 Otsu 谷底自适应到 0.181（落在 0.24 与
        0.18 之间的谷间），第 14 帧（0.18）起连续低于阈值 → 边界
        第 14 帧（=280ms），仍远早于下一 token 起点（600ms）。
        """
        # 帧 0-11 有声(1.0)；12-19 分离残留缓慢衰减
        # (0.30,0.24,0.18,0.14,0.11,0.09,0.07,0.05)；20-39 残底(0.04)
        residual = [0.30, 0.24, 0.18, 0.14, 0.11, 0.09, 0.07, 0.05]
        energies = [1.0] * 12 + residual + [0.04] * 20
        spans = self._spans([(0, 10), (30, 32)], energies)
        assert spans[0].end_ms == 14 * 20

    def test_silence_boundary_min_frames(self):
        """持续静音需连续 ≥TAIL_SILENCE_MIN_FRAMES 帧，瞬时低谷不截断。

        长窗口（35 帧）下自适应要求仍为标准值 4。
        """
        from strange_uta_game.backend.application.ai_timing.worker.providers import (
            TAIL_SILENCE_MIN_FRAMES,
            _silence_boundary,
        )

        energies = [1.0] * 20 + [0.0] * 3 + [1.0] * 7 + [0.0] * 10
        # 阈值 0.15×mean(=0.675) = 0.101；3 帧低谷不算静音
        b = _silence_boundary(energies, 0.15 * sum(energies) / len(energies), 5, 40)
        assert b == 30  # 第一段 ≥4 帧静音的起点
        assert TAIL_SILENCE_MIN_FRAMES == 4

    def test_otsu_threshold_finds_valley_between_modes(self):
        """Otsu 谷底：双峰分布（发声簇+残留簇）阈值落在两簇之间的谷间。"""
        from strange_uta_game.backend.application.ai_timing.worker.providers import (
            _otsu_power_threshold,
        )

        voiced = [0.6, 0.8, 0.9, 1.0, 1.1, 1.2, 1.0, 0.9, 0.8, 0.7,
                  1.0, 1.1, 0.9, 0.8, 1.0, 1.2, 0.7, 0.9, 1.0, 0.8]
        residue = [0.02, 0.03, 0.04, 0.05, 0.06, 0.03, 0.04, 0.05,
                   0.02, 0.06, 0.04, 0.03, 0.05, 0.02, 0.04, 0.06] * 2
        t = _otsu_power_threshold(voiced + residue)
        assert t is not None
        # 谷间语义：残留簇全部低于阈值、发声簇全部高于
        assert max(residue) < t < min(voiced)

    def test_otsu_threshold_digital_zero_silence(self):
        """数字静音（精确 0 功率）与有声双峰：地板化后谷底仍可判。"""
        from strange_uta_game.backend.application.ai_timing.worker.providers import (
            _otsu_power_threshold,
        )

        t = _otsu_power_threshold([1.0] * 15 + [0.0] * 25)
        assert t is not None
        assert 0.0 < t < 1.0

    def test_otsu_threshold_unimodal_returns_none(self):
        """单峰分布（两簇对数均值距 <6dB）：切分无意义 → None 退兜底。"""
        from strange_uta_game.backend.application.ai_timing.worker.providers import (
            _otsu_power_threshold,
        )

        narrow = [0.9, 1.0, 1.1, 1.05, 0.95, 1.0, 1.02, 0.98,
                  1.0, 1.03, 0.97, 1.01, 0.99, 1.0, 1.04, 0.96] * 2
        assert _otsu_power_threshold(narrow) is None

    def test_otsu_threshold_extreme_share_returns_none(self):
        """切分落在分布极端（一类占比 <5%）：谷底不可信 → None 退兜底。"""
        from strange_uta_game.backend.application.ai_timing.worker.providers import (
            _otsu_power_threshold,
        )

        # 99% 数字静音、1% 有声：谷很深，但发声簇凑不满 5% 帧占比
        assert _otsu_power_threshold([0.0] * 198 + [1.0] * 2) is None

    def test_criterion_hit_rate_logged(self, monkeypatch):
        """命中率日志：判据模式 + 命中/窗口数写 ailog（调参不靠体感）。"""
        from strange_uta_game.backend.application.ai_timing import ailog as ailog_mod

        captured = []
        monkeypatch.setattr(
            ailog_mod, "ailog", lambda src, msg: captured.append((src, msg))
        )
        # 两个 token 都有窗口且都裁到静音边界 → 命中 2/2
        self._spans([(0, 10), (30, 32)], [1.0] * 15 + [0.0] * 25)
        assert any(
            src == "worker" and "Otsu" in msg and "命中 2/2" in msg
            for src, msg in captured
        )

    def test_adaptive_min_frames_values(self):
        """短窗自适应：要求 = min(4, ceil(窗口/2))，下限 1。"""
        from strange_uta_game.backend.application.ai_timing.worker.providers import (
            _adaptive_min_frames,
        )

        assert _adaptive_min_frames(0) == 1
        assert _adaptive_min_frames(1) == 1
        assert _adaptive_min_frames(2) == 1
        assert _adaptive_min_frames(3) == 2
        assert _adaptive_min_frames(4) == 2
        assert _adaptive_min_frames(5) == 3
        assert _adaptive_min_frames(7) == 4
        assert _adaptive_min_frames(8) == 4
        assert _adaptive_min_frames(100) == 4

    def test_short_gap_detects_silence_adaptively(self):
        """短于 80ms 的字间间隙也能判出静音（不再整段吸附）。

        旧口径固定 4 帧：3 帧窗口永远凑不满，终点必然吸附下一 token
        起点（停顿点与下一字符首时间戳重合）。自适应折半后 2 帧即可。
        """
        # 帧 0-20 有声、21-22 静音、23 起下一 token 有声
        energies = [1.0] * 21 + [0.0] * 2 + [1.0] * 10
        spans = self._spans([(0, 20), (23, 25)], energies)
        # 窗口 3 帧 → 要求 2 帧 → 静音边界=第 21 帧=420ms
        assert spans[0].end_ms == 21 * 20

    def test_snap_end_with_backoff_ordering(self):
        """吸附回退 20ms 的保序约束：不逆序、不早于自身起点+20ms、不越 cand。"""
        from strange_uta_game.backend.application.ai_timing.worker.providers import (
            TAIL_SNAP_BACKOFF_MS,
            _snap_end_with_backoff,
        )

        assert TAIL_SNAP_BACKOFF_MS == 20
        # 常规：cand-20
        assert _snap_end_with_backoff(1000, 1020, 1100) == 1080
        # 间隙偏小：cand-20 早于自身起点+20 → 取起点+20（不逆序）
        assert _snap_end_with_backoff(1000, 1015, 1030) == 1020
        # 回退不得早于自身起点+20（与前一时间戳至少保留 20ms）
        assert _snap_end_with_backoff(1000, 1005, 1030) == 1020
        # 极端小间隙（起点+20 超过 cand）：保序优先，退化为紧贴 cand
        assert _snap_end_with_backoff(1000, 1010, 1015) == 1015


class TestExternalInterpreterBootstrap:
    """外部解释器（托管 PyMSS runtime 等）的 worker 启动方式。

    嵌入式 Python 发行版带 ``pythonXXX._pth``，会完全忽略 PYTHONPATH：
    ``-m`` 直接 ModuleNotFoundError。必须用 runpy 引导把包根注入
    sys.path（2026-08 托管 runtime 上实测复现并验证）。
    """

    def _capture_popen(self, monkeypatch):
        captured = {}

        class _FakeProc:
            def __init__(self):
                self.stdin = None
                self.stdout = None

            def poll(self):
                return 0

        def _fake_popen(cmd, **kwargs):
            captured["cmd"] = list(cmd)
            captured["env"] = kwargs.get("env")
            return _FakeProc()

        monkeypatch.setattr(
            "strange_uta_game.backend.application.ai_timing.worker.client.subprocess.Popen",
            _fake_popen,
        )
        return captured

    def test_external_interpreter_uses_runpy_bootstrap(self, monkeypatch):
        from strange_uta_game.backend.application.ai_timing.worker.client import (
            AlignmentWorkerClient,
        )

        captured = self._capture_popen(monkeypatch)
        client = AlignmentWorkerClient(python_exe="C:/managed/python.exe")
        client._ensure_started()
        cmd = captured["cmd"]
        assert cmd[0] == "C:/managed/python.exe"
        assert cmd[1] == "-c"
        # 包根作为 argv 注入，模块名进 runpy 代码
        assert len(cmd) == 4 and cmd[3].endswith("src")
        assert "strange_uta_game.backend.application.ai_timing.worker" in cmd[2]
        assert "runpy" in cmd[2]

    def test_bootstrap_appends_package_root_not_insert(self, monkeypatch):
        """包根必须 append 到 sys.path 尾部（不能 insert(0)）。

        回归：frozen 包根（_internal）里混着 PyInstaller 为宿主 Python
        （3.13）收集的 stdlib 扩展与 pythonXXX.dll；insert(0) 会让运行
        环境（嵌入式 3.12）import unicodedata 时加载到 3.13 版 .pyd，
        直接 "Module use of python313.dll conflicts"（打包版实测）。
        append 保证运行环境自带 stdlib 优先，包根仅作兜底。
        """
        from strange_uta_game.backend.application.ai_timing.worker.client import (
            AlignmentWorkerClient,
        )

        captured = self._capture_popen(monkeypatch)
        client = AlignmentWorkerClient(python_exe="C:/managed/python.exe")
        client._ensure_started()
        bootstrap = captured["cmd"][2]
        assert "sys.path.append(sys.argv.pop(1))" in bootstrap
        assert "insert" not in bootstrap
        # 包根也不进 PYTHONPATH：对非嵌入式 Python 它排在 stdlib 前，
        # 同样会遮蔽运行环境自带版本
        env = captured["env"]
        assert "PYTHONPATH" not in env

    def test_same_interpreter_keeps_dash_m(self, monkeypatch):
        import sys as _sys

        from strange_uta_game.backend.application.ai_timing.worker.client import (
            AlignmentWorkerClient,
        )

        captured = self._capture_popen(monkeypatch)
        client = AlignmentWorkerClient(python_exe=_sys.executable)
        client._ensure_started()
        cmd = captured["cmd"]
        assert cmd[1:3] == [
            "-m",
            "strange_uta_game.backend.application.ai_timing.worker",
        ]


class TestWordGroupResplit:
    """拉丁词组词内边界按子 token 数比例切分（手工拆分英文音节修正）。"""

    def test_proportional_split(self):
        from strange_uta_game.backend.application.ai_timing.worker.providers import (
            apply_word_group_resplit,
        )

        # 权重 2/1/3，词区间 [10, 22)：边界 10, 14, 16, 22
        grouped = [(10, 12), (12, 13), (13, 22)]  # Viterbi 原始词内边界（不可靠）
        groups = [[5, 6], [7], [8, 9, 10]]
        out = apply_word_group_resplit(grouped, groups, [[0, 1, 2]])
        assert out == [(10, 14), (14, 16), (16, 22)]

    def test_single_and_invalid_groups_ignored(self):
        from strange_uta_game.backend.application.ai_timing.worker.providers import (
            apply_word_group_resplit,
        )

        grouped = [(0, 10), (10, 20)]
        # 单元素组、越界索引：原样保留
        out = apply_word_group_resplit(grouped, [[1], [2]], [[0], [0, 5]])
        assert out == grouped
        # 词区间非法（末组终点 2 早于首组起点 5）：原样保留
        out2 = apply_word_group_resplit(
            [(5, 8), (3, 2)], [[1], [2]], [[0, 1]]
        )
        assert out2 == [(5, 8), (3, 2)]


class TestFrozenPackageRoot:
    """frozen 包根：spec datas 已把源码树收进 _internal（sys._MEIPASS）。"""

    def test_frozen_uses_meipass(self, monkeypatch, tmp_path):
        import sys as _sys
        from pathlib import Path

        from strange_uta_game.backend.application.ai_timing.worker.client import (
            AlignmentWorkerClient,
        )

        internal = tmp_path / "_internal"
        internal.mkdir()
        monkeypatch.setattr(_sys, "frozen", True, raising=False)
        monkeypatch.setattr(_sys, "_MEIPASS", str(internal), raising=False)
        assert AlignmentWorkerClient._package_root() == internal
        # frozen 宿主永远走外部解释器路径（runpy 引导）
        assert AlignmentWorkerClient()._is_same_interpreter() is False

    def test_frozen_without_meipass_falls_back_to_exe_dir(
        self, monkeypatch
    ):
        import sys as _sys
        from pathlib import Path

        from strange_uta_game.backend.application.ai_timing.worker.client import (
            AlignmentWorkerClient,
        )

        monkeypatch.setattr(_sys, "frozen", True, raising=False)
        monkeypatch.delattr(_sys, "_MEIPASS", raising=False)
        assert AlignmentWorkerClient._package_root() == Path(
            _sys.executable
        ).resolve().parent


class TestClientLifecycleHygiene:
    """G5/G10：stderr 临时文件回收与启动窗口期取消不丢失。"""

    def test_close_removes_stderr_temp_file(self, tmp_path):
        """close() 必须删除 stderr 临时文件（此前 %TEMP% 无限累积）。"""
        request = _fake_request()
        with AlignmentWorkerClient() as client:
            client.run(
                request,
                audio_path=str(tmp_path / "v.wav"),
                model_spec=_FAKE_MODEL,
            )
            stderr_name = getattr(client, "_stderr_file", None)
            assert stderr_name is not None, "启动后应持有 stderr 临时文件"
            stderr_path = Path(stderr_name.name)
            assert stderr_path.is_file()
        # with 退出 = close()：临时文件随句柄一并删除
        assert not stderr_path.exists()

    def test_ensure_started_discards_stale_stderr_file(self, tmp_path):
        """重启前先回收上一轮 stderr 临时文件（覆盖式打开曾令旧句柄
        永久泄漏在 %TEMP%）。"""
        client = AlignmentWorkerClient()
        try:
            client._python_exe = "definitely-missing-python.exe"
            with pytest.raises(AlignmentWorkerError):
                client._ensure_started()
            # 失败路径同样不残留旧文件
            assert getattr(client, "_stderr_file", None) is None

            # 预置一个"旧"临时文件句柄，再次启动应先被清理
            import tempfile as _tf

            stale = open(
                _tf.NamedTemporaryFile(prefix="krok-aitiming-stderr-", delete=False).name,
                "w",
                encoding="utf-8",
            )
            stale_path = Path(stale.name)
            client._stderr_file = stale
            client._python_exe = "definitely-missing-python.exe"
            with pytest.raises(AlignmentWorkerError):
                client._ensure_started()
            assert not stale_path.exists()
        finally:
            client.close()

    def test_cancel_before_start_still_cancels(self, tmp_path):
        """G10：启动窗口期的 cancel()（proc 尚为 None）不能被
        _ensure_started 的 clear 吞掉——任务须以「已取消」收场而非
        悄悄跑完。"""
        request = _fake_request(n_tokens=50, fake_duration_ms=5000, fake_delay_ms=60)
        client = AlignmentWorkerClient()
        client.cancel()  # 进程未启动时请求取消
        outcomes = {}

        def _run():
            try:
                client.run(
                    request,
                    audio_path=str(tmp_path / "v.wav"),
                    model_spec=_FAKE_MODEL,
                )
                outcomes["status"] = "done"
            except AlignmentWorkerCancelled:
                outcomes["status"] = "cancelled"
            except Exception as exc:  # noqa: BLE001
                outcomes["status"] = f"error: {exc}"

        thread = threading.Thread(target=_run)
        thread.start()
        thread.join(timeout=20)
        client.close()

        assert outcomes.get("status") == "cancelled"
