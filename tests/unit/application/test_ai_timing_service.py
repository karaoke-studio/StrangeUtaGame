"""AI 打轴阶段 F：编排服务测试（无 Qt、无真实模型）。

worker / 分离执行器全部进程内注入；验证执行链路、缓存命中跳过推理、
前置阻断（缺音频/缺口/缺人声/多候选）、漂移检测与取消传播。
"""

from pathlib import Path

import pytest

from strange_uta_game.backend.application.ai_timing.alignment import (
    AlignmentRequest,
    AlignmentResult,
    EmissionSpan,
    build_alignment_request,
)
from strange_uta_game.backend.application.ai_timing.models import (
    ModelManifest,
    ModelRegistry,
)
from strange_uta_game.backend.application.ai_timing.resolver import (
    PronunciationResolver,
)
from strange_uta_game.backend.application.ai_timing.runtime import AiRuntimeManager
from strange_uta_game.backend.application.ai_timing.service import (
    WORKER_RUN_TIMEOUT_S,
    AiTimingError,
    AiTimingService,
)
from strange_uta_game.backend.application.ai_timing.settings import AiTimingSettings
from strange_uta_game.backend.application.ai_timing.vocals import (
    AiCache,
    VocalPreparationService,
)
from strange_uta_game.backend.domain import (
    Character,
    Project,
    Ruby,
    RubyPart,
    Sentence,
)
from strange_uta_game.backend.infrastructure.parsers.ruby_analyzer import (
    DummyAnalyzer,
)


class TestPackageExports:
    def test_service_reachable_from_package_root(self):
        """包级导出回归：timing_interface._build_ai_timing_service 从包根导入
        全部名字——2026-08 曾漏导出 AiTimingService 导致点击按钮即
        ImportError（测试都走子模块直连路径而漏测）。"""
        from strange_uta_game.backend.application import ai_timing

        for name in (
            "AiCache",
            "AiRuntimeManager",
            "AiTimingService",
            "ModelDownloadService",
            "ModelRegistry",
            "PronunciationResolver",
            "VocalPreparationService",
            "load_ai_timing_settings",
            "resolve_model_root",
        ):
            assert hasattr(ai_timing, name), name


class _FakeWorker:
    """进程内假 worker：按 token 均分区间，可注入失败。"""

    def __init__(self, fail=False, spans_override=None):
        self.fail = fail
        self.spans_override = spans_override
        self.calls = []
        self.last_timeout_s = "<unset>"

    def run(self, request, audio_path, model_spec, on_progress=None, timeout_s=None):
        self.calls.append((request, audio_path, model_spec))
        self.last_timeout_s = timeout_s
        if on_progress:
            on_progress("load", 50, "加载模型")
        if self.fail:
            raise RuntimeError("engine exploded")
        if self.spans_override is not None:
            spans = self.spans_override
        else:
            n = len(request.tokens)
            step = 1000 // max(1, n)
            spans = [
                EmissionSpan(
                    token_index=t.index,
                    start_ms=i * step,
                    end_ms=(i + 1) * step,
                )
                for i, t in enumerate(request.tokens)
            ]
        return AlignmentResult(
            annotation_digest=request.annotation_digest,
            model_id=model_spec.get("model_id", "fake"),
            spans=spans,
        )


def _project():
    """两行全假名工程（假名自读 → 无缺口）。"""
    project = Project()
    s1 = Sentence(
        singer_id="s1",
        characters=[
            Character(char="あ", check_count=1, ruby=None, singer_id="s1"),
            Character(char="か", check_count=1, ruby=None, singer_id="s1"),
        ],
    )
    s2 = Sentence(
        singer_id="s1",
        characters=[Character(char="さ", check_count=1, ruby=None, singer_id="s1")],
    )
    project.sentences = [s1, s2]
    return project


def _make_service(
    tmp_path,
    *,
    worker=None,
    separation_executor=None,
    vocal_file=None,
    session_finder=None,
    separation_identity=None,
    settings=None,
    with_vocal=True,
):
    audio = tmp_path / "song.flac"
    if not audio.exists():
        audio.write_bytes(b"audio-bytes")
    vocal = vocal_file or (tmp_path / "song_人声.wav")
    if with_vocal and not vocal.exists():
        vocal.write_bytes(b"vocal-bytes")
    cache = AiCache(tmp_path / "ai_cache")
    vocal_service = VocalPreparationService(
        cache, session_vocal_finder=session_finder
    )
    settings = settings or AiTimingSettings(provider="wav2vec2")
    registry = ModelRegistry(tmp_path / "models")
    # §8.1 执行前快检要求模型已注册；测试统一预装默认模型
    registry.register(
        ModelManifest(
            model_id="NextFire/mms-300m-ForcedAligner-karaoke-ja-Latn",
            provider="wav2vec2",
            revision="main",
        )
    )
    worker = worker or _FakeWorker()
    service = AiTimingService(
        settings=settings,
        cache=cache,
        registry=registry,
        runtime=AiRuntimeManager(),
        vocal_service=vocal_service,
        resolver=PronunciationResolver(analyzer=DummyAnalyzer(), chinese_mode=False),
        worker_factory=lambda python: worker,
        separation_executor=separation_executor,
        separation_identity=separation_identity
        or (lambda: {"model": "inst_v1e", "stem": "人声", "params": {}}),
    )
    return service, audio


class TestSnapshot:
    def test_snapshot_ok_with_sibling_vocal(self, tmp_path):
        service, audio = _make_service(tmp_path)
        snap = service.snapshot(_project(), str(audio), probe_runtime=False)
        assert snap.audio_ok and snap.project_ok and snap.has_content
        assert snap.pending_units == 0
        assert snap.vocal.state == "sibling"
        # 测试夹具已预装模型 → 模型状态就绪，不构成阻断
        assert snap.model is not None and snap.model.is_ready
        assert not any("模型" in r for r in snap.blocking_reasons)
        assert snap.separation_follows_host is False  # 未注入宿主
        assert snap.cache_root is not None

    @pytest.mark.parametrize(
        ("provider", "tail_correct"), [("wav2vec2", 0), ("mms_fa", 3)]
    )
    def test_model_specific_tail_correction_options(
        self, tmp_path, provider, tail_correct
    ):
        worker = _FakeWorker()
        service, audio = _make_service(
            tmp_path, worker=worker, settings=AiTimingSettings(provider=provider)
        )
        service.execute(_project(), str(audio))
        options = worker.calls[0][0].options
        assert options["tail_correct"] == tail_correct
        assert options["tail_snap"] is bool(tail_correct)
        assert options["tail_silence"] == 5

    def test_snapshot_no_audio(self, tmp_path):
        service, _ = _make_service(tmp_path)
        snap = service.snapshot(_project(), None, probe_runtime=False)
        assert not snap.audio_ok
        assert "未加载音频" in snap.blocking_reasons

    def test_snapshot_pending_units(self, tmp_path):
        service, audio = _make_service(tmp_path)
        project = _project()
        # 制造缺口：汉字无 ruby
        project.sentences[0].characters[0] = Character(
            char="赤", check_count=1, ruby=None, singer_id="s1"
        )
        snap = service.snapshot(project, str(audio), probe_runtime=False)
        assert snap.pending_units == 1
        assert any("缺少读音" in r for r in snap.blocking_reasons)
        # 阻断提示直接指出缺注音的字（行/列/字符），不再是纯数量
        reason = next(
            r for r in snap.blocking_reasons if "缺少读音" in r
        )
        assert "第 1 行第 1 字「赤」" in reason
        assert snap.pending_units_detail == ["第 1 行第 1 字「赤」"]


class TestExecute:
    def test_full_run_returns_applicable_command(self, tmp_path):
        service, audio = _make_service(tmp_path)
        events = []
        cmd = service.execute(
            _project(),
            str(audio),
            on_progress=lambda s, p, m: events.append((s, p, m)),
        )
        assert cmd is not None
        # 成功收尾必须补发 100：UI 进度条依赖最后一条信号走满
        # （2026-08 用户反馈任务完成但进度条停在 99% 未走完）
        assert events[-1][:2] == ("apply", 100)
        # 调用方（CommandManager）执行命令后时间戳被覆盖
        cmd.execute()
        project = _project()  # 命令持有的是自己的 project 实例
        cmd_project = cmd._project
        assert cmd_project.sentences[0].characters[0].timestamps == [0]
        assert cmd_project.sentences[0].characters[1].timestamps == [333]
        assert cmd_project.sentences[1].characters[0].timestamps == [666]

    def test_cache_hit_skips_worker(self, tmp_path):
        worker = _FakeWorker()
        service, audio = _make_service(tmp_path, worker=worker)
        cmd = service.execute(_project(), str(audio))
        assert len(worker.calls) == 1
        worker2 = _FakeWorker()
        service2, audio2 = _make_service(tmp_path, worker=worker2)
        # 同一 tmp_path：复用同一缓存（第二次执行命中缓存）
        service2._cache = service._cache
        service2._vocal_service._cache = service._cache
        cmd2 = service2.execute(_project(), str(audio))
        assert len(worker2.calls) == 0  # 未再推理
        assert cmd2 is not None

    def test_missing_audio_blocks(self, tmp_path):
        service, _ = _make_service(tmp_path)
        with pytest.raises(AiTimingError, match="音频"):
            service.execute(_project(), str(tmp_path / "nope.flac"))

    def test_pending_units_block_with_location(self, tmp_path):
        service, audio = _make_service(tmp_path)
        project = _project()
        project.sentences[0].characters[0] = Character(
            char="赤", check_count=1, ruby=None, singer_id="s1"
        )
        with pytest.raises(AiTimingError, match="赤.*缺少读音"):
            service.execute(project, str(audio))

    def test_multiple_sibling_vocals_need_choice(self, tmp_path):
        (tmp_path / "song_人声.wav").write_bytes(b"a")
        (tmp_path / "song_人声.flac").write_bytes(b"b")
        service, audio = _make_service(tmp_path)
        with pytest.raises(AiTimingError, match="多个人声文件") as exc_info:
            service.execute(_project(), str(audio))
        assert len(exc_info.value.vocal_choices) == 2

    def test_separation_missing_blocks_without_executor(self, tmp_path):
        service, audio = _make_service(tmp_path)
        (tmp_path / "song_人声.wav").unlink()  # 制造无可用人声状态
        with pytest.raises(AiTimingError, match="没有可复用的人声"):
            service.execute(_project(), str(audio))

    def test_separation_executor_registers_vocal(self, tmp_path):
        fresh = tmp_path / "fresh_vocal.wav"
        fresh.write_bytes(b"fresh")
        calls = {}

        def executor(source, progress, cancel):
            calls["source"] = source
            return fresh

        service, audio = _make_service(tmp_path, separation_executor=executor)
        (tmp_path / "song_人声.wav").unlink()  # 制造无可用人声状态
        cmd = service.execute(_project(), str(audio))
        assert cmd is not None
        assert calls["source"] == audio
        # 分离产物已入缓存：再执行一次命中人声缓存，不再调分离
        calls.pop("source", None)
        cmd2 = service.execute(_project(), str(audio))
        assert cmd2 is not None
        assert "source" not in calls

    def test_separation_executor_tuple_identity_used_for_cache(
        self, tmp_path
    ):
        """执行器返回 (path, identity)：embedded 宿主回落内置分离时，
        缓存登记必须跟随实际执行者身份，不得用执行前解析的宿主模型名。"""
        fresh = tmp_path / "fresh_vocal.wav"
        fresh.write_bytes(b"fresh")

        def executor(source, progress, cancel):
            return fresh, {
                "model": "builtin.onnx",
                "stem": "人声",
                "params": {"x": 1},
            }

        service, audio = _make_service(
            tmp_path,
            separation_executor=executor,
            separation_identity=lambda: {
                "model": "host-model",
                "stem": "人声",
                "params": {},
            },
        )
        (tmp_path / "song_人声.wav").unlink()
        registered = {}
        orig = service._vocal_service.register_separated_vocal

        def _reg(*args, **kwargs):
            registered["model"] = kwargs.get("separation_model")
            return orig(*args, **kwargs)

        service._vocal_service.register_separated_vocal = _reg
        cmd = service.execute(_project(), str(audio))
        assert cmd is not None
        assert registered["model"] == "builtin.onnx"

    def test_separation_progress_band_and_monotonic(self, tmp_path):
        """分离内部 0-100 必须压进 12-14 区间，整体进度全程单调：
        2026-08 用户反馈任务期间进度冲到 100 又回落（分离 100 →
        对齐 15），观感如同进度条错乱。"""
        fresh = tmp_path / "fresh_vocal.wav"
        fresh.write_bytes(b"fresh")

        def executor(source, progress, cancel):
            for pct in (0, 30, 60, 100):
                progress("separation", pct, f"分离中 {pct}%")
            return fresh

        service, audio = _make_service(tmp_path, separation_executor=executor)
        (tmp_path / "song_人声.wav").unlink()  # 制造无可用人声状态
        events = []
        cmd = service.execute(
            _project(),
            str(audio),
            on_progress=lambda s, p, m: events.append((s, p, m)),
        )
        assert cmd is not None
        sep = [p for s, p, _ in events if s == "separation"]
        assert all(12 <= p <= 14 for p in sep)  # 不冲顶、不越 prepare 15
        assert sep[-1] == 14  # 分离完成给后续阶段留出空间
        percents = [p for _, p, _ in events]
        assert all(b >= a for a, b in zip(percents, percents[1:]))

    def test_worker_failure_becomes_chinese_error(self, tmp_path):
        worker = _FakeWorker(fail=True)
        service, audio = _make_service(tmp_path, worker=worker)
        with pytest.raises(AiTimingError, match="AI 打轴执行失败"):
            service.execute(_project(), str(audio))

    def test_invalid_result_blocks_and_not_cached(self, tmp_path):
        worker = _FakeWorker(spans_override=[EmissionSpan(0, 0, 10)])
        service, audio = _make_service(tmp_path, worker=worker)
        with pytest.raises(AiTimingError, match="覆盖不完整|校验|结果"):
            service.execute(_project(), str(audio))

    def test_drift_after_run_blocks_command_build(self, tmp_path):
        """worker 完成后工程标注被修改 → 命令构建前阻断。"""
        project = _project()
        resolver = PronunciationResolver(
            analyzer=DummyAnalyzer(), chinese_mode=False
        )
        plan = resolver.resolve_project(project)
        request = build_alignment_request(plan)
        result = AlignmentResult(
            annotation_digest=plan.annotation_digest,
            model_id="fake",
            spans=[
                EmissionSpan(t.index, i * 100, i * 100 + 50)
                for i, t in enumerate(request.tokens)
            ],
        )
        # 模拟执行期间工程被修改（标注变化）
        project.sentences[0].characters[0].set_ruby(
            Ruby(parts=[RubyPart(text="あ")])
        )
        with pytest.raises(AiTimingError, match="发生了变化"):
            AiTimingService._build_command(project, plan, request, result)

    def test_cancel_before_worker_propagates(self, tmp_path):
        service, audio = _make_service(tmp_path)
        with pytest.raises(AiTimingError, match="已取消"):
            service.execute(_project(), str(audio), is_cancelled=lambda: True)

    def test_progress_receives_all_stages(self, tmp_path):
        service, audio = _make_service(tmp_path)
        stages = []
        service.execute(
            _project(),
            str(audio),
            on_progress=lambda s, p, m: stages.append(s),
        )
        for expected in ("prepare", "fingerprint", "vocal", "cache", "align", "apply"):
            assert expected in stages


class TestModelResolution:
    def test_worker_gets_local_model_path_when_installed(self, tmp_path):
        registry = ModelRegistry(tmp_path / "models")
        registry.register(
            ModelManifest(
                model_id="NextFire/mms-300m-ForcedAligner-karaoke-ja-Latn",
                provider="wav2vec2",
                revision="main",
            )
        )
        worker = _FakeWorker()
        cache = AiCache(tmp_path / "ai_cache")
        (tmp_path / "song.flac").write_bytes(b"a")
        (tmp_path / "song_人声.wav").write_bytes(b"v")
        service = AiTimingService(
            settings=AiTimingSettings(),
            cache=cache,
            registry=registry,
            vocal_service=VocalPreparationService(cache),
            resolver=PronunciationResolver(
                analyzer=DummyAnalyzer(), chinese_mode=False
            ),
            worker_factory=lambda python: worker,
            separation_identity=lambda: {
                "model": "inst_v1e",
                "stem": "人声",
                "params": {},
            },
        )
        cmd = service.execute(_project(), str(tmp_path / "song.flac"))
        assert cmd is not None
        _, _, model_spec = worker.calls[0]
        assert str(tmp_path / "models") in model_spec["model_id"]


class TestExecutePrechecks:
    """2026-08 审查补充：§8.1 执行前快检。"""

    def test_missing_model_blocks_before_worker(self, tmp_path):
        """模型未注册 → 不启动 worker 直接中文阻断。"""
        worker = _FakeWorker()
        service, audio = _make_service(tmp_path, worker=worker)
        # 制造模型缺失：换一个未注册的 model_id
        service._settings.wav2vec2_model_id = "someone/other-model"
        with pytest.raises(AiTimingError, match="对齐模型未就绪"):
            service.execute(_project(), str(audio))
        assert worker.calls == []

    def test_bad_runtime_python_blocks(self, tmp_path):
        """配置的 Runtime 解释器不存在 → 阻断。"""
        worker = _FakeWorker()
        service, audio = _make_service(tmp_path, worker=worker)
        service._settings.runtime_python = str(tmp_path / "nope" / "python.exe")
        with pytest.raises(AiTimingError, match="解释器不存在"):
            service.execute(_project(), str(audio))
        assert worker.calls == []

    def test_vocal_choice_overrides_discovery(self, tmp_path):
        """弹窗内选择的人声文件优先于发现顺序（§6.1 多候选）。"""
        chosen = tmp_path / "picked_人声.flac"
        chosen.write_bytes(b"picked")
        worker = _FakeWorker()
        service, audio = _make_service(tmp_path, worker=worker)
        cmd = service.execute(_project(), str(audio), vocal_choice=chosen)
        assert cmd is not None
        _, used_audio, _ = worker.calls[0]
        assert Path(used_audio) == chosen


class TestSkipSeparation:
    """弹窗「我已分离过人声」：跳过人声分离，直接用原始音频对齐。"""

    def _service_without_vocal(self, tmp_path, *, worker=None, executor=None):
        return _make_service(
            tmp_path,
            worker=worker,
            separation_executor=executor,
            with_vocal=False,
        )

    def test_snapshot_reflects_setting_and_drops_separation_block(self, tmp_path):
        service, audio = self._service_without_vocal(tmp_path)
        snap = service.snapshot(_project(), str(audio), probe_runtime=False)
        assert snap.vocal.state == "separation"
        assert snap.skip_separation is False
        assert any("分离组件未就绪" in r for r in snap.blocking_reasons)

        service._settings.skip_separation = True
        snap = service.snapshot(_project(), str(audio), probe_runtime=False)
        assert snap.skip_separation is True
        assert not any("分离组件未就绪" in r for r in snap.blocking_reasons)

    def test_execute_aligns_original_audio_without_separation(self, tmp_path):
        worker = _FakeWorker()
        service, audio = self._service_without_vocal(tmp_path, worker=worker)
        service._settings.skip_separation = True
        events = []
        cmd = service.execute(
            _project(),
            str(audio),
            on_progress=lambda s, p, m: events.append((s, p, m)),
        )
        assert cmd is not None
        _, used_audio, _ = worker.calls[0]
        assert Path(used_audio) == audio
        assert any("已跳过人声分离" in message for _, _, message in events)

    def test_skip_never_invokes_separation_executor(self, tmp_path):
        calls = []

        def _executor(source, progress, cancel):  # pragma: no cover - 不应被调用
            calls.append(Path(source))
            return source

        service, audio = self._service_without_vocal(tmp_path, executor=_executor)
        service._settings.skip_separation = True
        assert service.execute(_project(), str(audio)) is not None
        assert calls == []

    def test_unchecked_still_runs_separation(self, tmp_path):
        made = tmp_path / "made_人声.wav"
        calls = []

        def _executor(source, progress, cancel):
            calls.append(Path(source))
            made.write_bytes(b"v")
            return made

        service, audio = self._service_without_vocal(tmp_path, executor=_executor)
        assert service.execute(_project(), str(audio)) is not None
        assert calls == [audio]

    def test_skip_does_not_register_vocal_cache(self, tmp_path):
        """原音频直对齐不是分离产物：绝不能登记进人声缓存。"""
        service, audio = self._service_without_vocal(tmp_path)
        service._settings.skip_separation = True
        assert service.execute(_project(), str(audio)) is not None
        vocals_dir = tmp_path / "ai_cache" / "vocals"
        assert not vocals_dir.is_dir() or not any(vocals_dir.iterdir())

    def test_skip_with_reusable_vocal_still_reuses_it(self, tmp_path):
        """勾选只跳过分离：已有可复用人声时仍优先复用（不重复分离）。"""
        worker = _FakeWorker()
        service, audio = _make_service(tmp_path, worker=worker)
        service._settings.skip_separation = True
        assert service.execute(_project(), str(audio)) is not None
        _, used_audio, _ = worker.calls[0]
        assert Path(used_audio) == tmp_path / "song_人声.wav"

    def test_needs_choice_still_blocks_when_skip_checked(self, tmp_path):
        """多个人声候选仍需用户选择：勾选不能绕过该阻断。"""
        service, audio = self._service_without_vocal(tmp_path)
        (tmp_path / "song_人声.wav").write_bytes(b"a")
        (tmp_path / "song_人声.flac").write_bytes(b"b")
        service._settings.skip_separation = True
        snap = service.snapshot(_project(), str(audio), probe_runtime=False)
        assert any("多个人声文件" in r for r in snap.blocking_reasons)
        with pytest.raises(AiTimingError) as excinfo:
            service.execute(_project(), str(audio))
        assert len(excinfo.value.vocal_choices) == 2

    def test_toggle_off_after_skip_does_not_reuse_raw_alignment(self, tmp_path):
        """先勾选（原音频直对齐）再取消勾选：必须重新分离并真正推理，
        不能命中基于原音频写入的对齐缓存（缓存键需区分输入来源）。"""
        worker = _FakeWorker()
        service, audio = self._service_without_vocal(tmp_path, worker=worker)
        service._settings.skip_separation = True
        assert service.execute(_project(), str(audio)) is not None
        assert len(worker.calls) == 1

        made = tmp_path / "made_人声.wav"
        sep_calls = []

        def _executor(source, progress, cancel):
            sep_calls.append(Path(source))
            made.write_bytes(b"v")
            return made

        worker2 = _FakeWorker()
        service2, _ = _make_service(
            tmp_path, worker=worker2, separation_executor=_executor, with_vocal=False
        )
        service2._settings.skip_separation = False
        assert service2.execute(_project(), str(audio)) is not None
        assert sep_calls == [audio]
        assert len(worker2.calls) == 1  # 未命中原音频直对齐的缓存
        _, used_audio, _ = worker2.calls[0]
        # 分离产物会登记进 AI 缓存（实际对齐的是缓存副本），但绝不能是
        # 第一次使用的原始音频
        assert Path(used_audio) != audio
        assert Path(used_audio).is_file()

    def test_toggle_on_after_separated_run_does_not_hit_old_cache(self, tmp_path):
        """先复用人声跑一次，再勾选且无人声可复用：缓存键不同、必须重新
        在原音频上推理，不能命中复用人声写入的旧结果。"""
        chosen = tmp_path / "chosen_人声.wav"
        chosen.write_bytes(b"v")
        worker = _FakeWorker()
        service, audio = self._service_without_vocal(tmp_path, worker=worker)
        assert (
            service.execute(_project(), str(audio), vocal_choice=chosen) is not None
        )
        assert len(worker.calls) == 1
        chosen.unlink()

        worker2 = _FakeWorker()
        service2, _ = self._service_without_vocal(tmp_path, worker=worker2)
        service2._settings.skip_separation = True
        assert service2.execute(_project(), str(audio)) is not None
        assert len(worker2.calls) == 1  # 未命中复用人声的旧缓存
        _, used_audio, _ = worker2.calls[0]
        assert Path(used_audio) == audio

    def test_window_degrade_keeps_vocal_input_in_cache_key(self, tmp_path):
        """分窗降级写入的缓存键也必须带 vocal_input（不能退化成整曲
        分离路径的键），否则之后换路径执行会静默命中原音频结果。"""
        import json as _json

        class _WindowRejectingWorker(_FakeWorker):
            def run(
                self,
                request,
                audio_path,
                model_spec,
                on_progress=None,
                timeout_s=None,
            ):
                if request.windows:
                    self.calls.append((request, audio_path, model_spec))
                    raise RuntimeError("worker 不支持分窗")
                return super().run(
                    request, audio_path, model_spec, on_progress, timeout_s
                )

        worker = _WindowRejectingWorker()
        service, audio = _make_service(
            tmp_path,
            worker=worker,
            settings=_window_settings(),
            with_vocal=False,
        )
        service._settings.skip_separation = True
        project = _project()
        project.audio_duration_ms = 20000
        project.sentences[0].characters[0].add_timestamp(2000)
        project.sentences[1].characters[0].add_timestamp(8000)
        assert service.execute(project, str(audio)) is not None
        assert len(worker.calls) == 2  # 首次被拒 + 降级整曲成功

        manifests = list(
            (tmp_path / "ai_cache" / "alignment").glob("*/manifest.json")
        )
        payloads = [
            _json.loads(path.read_text(encoding="utf-8")) for path in manifests
        ]
        assert any(
            payload.get("metadata", {}).get("options", {}).get("vocal_input")
            == "source_audio"
            for payload in payloads
        )


class TestWorkerLifecycleClose:
    """生命周期卫生：execute 结束（成败皆然）回收 worker 进程/管道。"""

    def test_worker_closed_on_success_and_failure(self, tmp_path):
        closed = []

        class _ClosableWorker(_FakeWorker):
            def close(self):
                closed.append(1)

        # 成功路径也回收
        ok_dir = tmp_path / "ok"
        ok_dir.mkdir()
        service, audio = _make_service(ok_dir, worker=_ClosableWorker())
        cmd = service.execute(_project(), str(audio), vocal_choice=None)
        assert cmd is not None and closed == [1]

        # 失败路径同样回收（独立目录，避免命中上一次的对齐缓存）
        closed.clear()
        bad_dir = tmp_path / "bad"
        bad_dir.mkdir()
        service, audio = _make_service(
            bad_dir, worker=_ClosableWorker(fail=True)
        )
        with pytest.raises(Exception, match="AI 打轴执行失败"):
            service.execute(_project(), str(audio), vocal_choice=None)
        assert closed == [1]


class TestCancelWiringAndTimeout:
    """G1：取消必须能到达 worker 客户端（协作取消 + 宽限击杀），
    worker.run 必须带硬超时——此前取消只在阶段边界轮询、worker 卡死
    时宿主永远挂起。"""

    def test_worker_run_receives_hard_timeout(self, tmp_path):
        worker = _FakeWorker()
        service, audio = _make_service(tmp_path, worker=worker)
        service.execute(_project(), str(audio))
        assert worker.last_timeout_s == WORKER_RUN_TIMEOUT_S

    def test_cancel_reaches_worker_client(self, tmp_path):
        import threading as _threading

        from strange_uta_game.backend.application.ai_timing.alignment import (
            AlignmentResult as _AR,
            EmissionSpan as _ES,
        )

        class _BlockingWorker:
            """模拟长推理：run() 阻塞直到 cancel() 到达。"""

            def __init__(self):
                self.cancel_called = _threading.Event()
                self.cancelled_seen = False

            def run(self, request, audio_path, model_spec, on_progress=None, timeout_s=None):
                # 阶段边界轮询 cancel() 永远是 False（取消不经宿主轮询，
                # 只能通过 client.cancel() 协作送达）
                while not self.cancel_called.wait(0.05):
                    pass
                self.cancelled_seen = True
                raise RuntimeError("已取消 AI 打轴")

            def cancel(self):
                self.cancel_called.set()

            def close(self):
                pass

        worker = _BlockingWorker()
        service, audio = _make_service(tmp_path, worker=worker)
        flipped = _threading.Event()

        def _cancelled():
            return flipped.is_set()

        timer = _threading.Timer(0.3, flipped.set)
        timer.start()
        try:
            with pytest.raises(AiTimingError, match="取消"):
                service.execute(_project(), str(audio), is_cancelled=_cancelled)
        finally:
            timer.cancel()
        # 取消经 service 的取消守望线程送达 client.cancel()
        assert worker.cancel_called.is_set()
        assert worker.cancelled_seen


def _window_settings():
    """显式选择「按歌词行分窗」的设置（上游评审：分窗必须用户可选）。"""
    return AiTimingSettings(provider="wav2vec2", align_scope="lrc_window")


class TestWindowsInjection:
    """LRC 锚点分窗接入执行链（契约不变式 1/2/3/4）。

    分窗为可选项：以下用例显式传入 align_scope="lrc_window" 的设置，
    默认整曲路径见 TestAlignScopeOption。
    """

    def _project_anchored(self, duration_ms=20000, second_anchor=8000):
        project = _project()
        project.audio_duration_ms = duration_ms
        project.sentences[0].characters[0].add_timestamp(2000)
        project.sentences[0].characters[1].add_timestamp(2400)
        project.sentences[1].characters[0].add_timestamp(second_anchor)
        return project

    def test_anchors_inject_windows_with_token_partition(self, tmp_path):
        worker = _FakeWorker()
        service, audio = _make_service(
            tmp_path, worker=worker, settings=_window_settings()
        )
        project = self._project_anchored()
        service.execute(project, str(audio))
        assert len(worker.calls) == 1
        request = worker.calls[0][0]
        assert request.windows, "应注入分窗"
        # token 分区：连续完整覆盖 [0, N)
        n = len(request.tokens)
        expected = 0
        for w in request.windows:
            assert w["token_lo"] == expected
            assert 0 <= w["start_ms"] < w["end_ms"] <= 20000
            expected = w["token_hi"]
        assert expected == n
        # start_ms 升序
        starts = [w["start_ms"] for w in request.windows]
        assert starts == sorted(starts)

    def test_no_anchors_windows_absent_and_cache_options_match(self, tmp_path):
        worker = _FakeWorker()
        service, audio = _make_service(
            tmp_path, worker=worker, settings=_window_settings()
        )
        project = _project()  # 无时间戳、无时长
        service.execute(project, str(audio))
        request = worker.calls[0][0]
        assert request.windows is None
        # 第二次执行：缓存命中且键不含 windows_digest
        worker2 = _FakeWorker()
        service2, _ = _make_service(
            tmp_path, worker=worker2, settings=_window_settings()
        )
        service2._cache = service._cache
        service2._vocal_service._cache = service._cache
        service2.execute(_project(), str(audio))
        assert len(worker2.calls) == 0

    def test_changing_anchor_changes_windows_digest_cache(self, tmp_path):
        worker_a = _FakeWorker()
        service_a, audio = _make_service(
            tmp_path, worker=worker_a, settings=_window_settings()
        )
        pa = self._project_anchored(second_anchor=8000)
        service_a.execute(pa, str(audio))

        worker_b = _FakeWorker()
        service_b, _ = _make_service(
            tmp_path, worker=worker_b, settings=_window_settings()
        )
        service_b._cache = service_a._cache
        service_b._vocal_service._cache = service_a._cache
        pb = self._project_anchored(second_anchor=9000)
        service_b.execute(pb, str(audio))
        # 锚点变了 → 缓存键应失效 → 再次推理
        assert len(worker_b.calls) == 1
        assert worker_a.calls[0][0].windows != worker_b.calls[0][0].windows

    def test_unsupported_windows_falls_back_to_full_decode(self, tmp_path):
        attempts = []

        class _NoWinWorker(_FakeWorker):
            def run(self, request, audio_path, model_spec, on_progress=None, timeout_s=None):
                attempts.append(request.windows)
                if request.windows:
                    raise RuntimeError("当前对齐后端不支持分窗")
                return super().run(
                    request,
                    audio_path,
                    model_spec,
                    on_progress=on_progress,
                    timeout_s=timeout_s,
                )

        worker = _NoWinWorker()
        service, audio = _make_service(
            tmp_path, worker=worker, settings=_window_settings()
        )
        project = self._project_anchored()
        cmd = service.execute(project, str(audio))
        assert cmd is not None
        # 首次带 windows 失败，降级重试无 windows 成功
        assert attempts[0], "首次应带分窗"
        assert attempts[-1] is None
        assert worker.calls[-1][0].windows is None

    def test_out_of_range_anchor_degrades_to_whole(self, tmp_path):
        """锚点越界的行（如换过更短音频的旧时间戳）不得让任务崩溃：
        探测到未覆盖行后安全退化整曲（PR #130 评审 P1-2）。"""
        worker = _FakeWorker()
        service, audio = _make_service(
            tmp_path, worker=worker, settings=_window_settings()
        )
        project = self._project_anchored(second_anchor=45000)  # 时长 20000
        cmd = service.execute(project, str(audio))
        assert cmd is not None
        assert len(worker.calls) == 1
        assert worker.calls[0][0].windows is None, "越界锚点应退化整曲"

    def test_out_of_range_leading_anchor_degrades_to_whole(self, tmp_path):
        worker = _FakeWorker()
        service, audio = _make_service(
            tmp_path, worker=worker, settings=_window_settings()
        )
        project = _project()
        project.audio_duration_ms = 20000
        project.sentences[0].characters[0].add_timestamp(25000)  # 越界（首行）
        project.sentences[1].characters[0].add_timestamp(8000)
        service.execute(project, str(audio))
        assert worker.calls[0][0].windows is None



class TestAlignScopeOption:
    """上游评审（PR #130）：分窗必须直观可选，不得直接替换整曲解码。

    以下用例锁定「默认整曲」这一行为契约——老用户升级后行为零变化。
    """

    def test_default_settings_is_whole_track(self):
        """默认设置必须是整曲（新增字段的默认值不得改为分窗）。"""
        assert AiTimingSettings().align_scope == "whole"

    def test_default_scope_never_injects_windows(self, tmp_path):
        """默认（整曲）：即使工程有行时间戳，也不得注入 windows。"""
        worker = _FakeWorker()
        service, audio = _make_service(tmp_path, worker=worker)
        project = _project()
        project.audio_duration_ms = 20000
        project.sentences[0].characters[0].add_timestamp(2000)
        project.sentences[1].characters[0].add_timestamp(8000)
        service.execute(project, str(audio))
        request = worker.calls[0][0]
        assert request.windows is None, "默认整曲不得注入分窗"

    def test_default_scope_reuses_cache_across_runs(self, tmp_path):
        """默认整曲：两次执行命中同一缓存键（与历史一致，不含 windows_digest）。

        以行为断言而非内部钩子：第二次不触发 worker 即证明缓存键稳定。
        """
        worker = _FakeWorker()
        service, audio = _make_service(tmp_path, worker=worker)

        def _anchored():
            p = _project()
            p.audio_duration_ms = 20000
            p.sentences[0].characters[0].add_timestamp(2000)
            return p

        service.execute(_anchored(), str(audio))
        assert len(worker.calls) == 1
        service.execute(_anchored(), str(audio))
        assert len(worker.calls) == 1, "同设置同工程应命中缓存"

    def test_scope_switch_does_not_hit_whole_track_cache(self, tmp_path):
        """切到分窗后不得命中整曲缓存（结果语义不同）。"""
        worker_a = _FakeWorker()
        service_a, audio = _make_service(tmp_path, worker=worker_a)
        project = _project()
        project.audio_duration_ms = 20000
        project.sentences[0].characters[0].add_timestamp(2000)
        project.sentences[1].characters[0].add_timestamp(8000)
        service_a.execute(project, str(audio))
        assert len(worker_a.calls) == 1

        # 同一缓存目录、同一工程，但改为分窗 → 必须重新推理
        worker_b = _FakeWorker()
        service_b, _ = _make_service(
            tmp_path, worker=worker_b, settings=_window_settings()
        )
        service_b._cache = service_a._cache
        service_b._vocal_service._cache = service_a._cache
        project2 = _project()
        project2.audio_duration_ms = 20000
        project2.sentences[0].characters[0].add_timestamp(2000)
        project2.sentences[1].characters[0].add_timestamp(8000)
        service_b.execute(project2, str(audio))
        assert len(worker_b.calls) == 1, "分窗与整曲缓存键必须不同"
