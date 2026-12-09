"""AI 打轴阶段 D：模型注册表 / 下载服务 / Runtime 探测 / 设置测试。

全部离线：下载走注入的 FakeTransport，pip 走注入 runner，
Runtime 探测用当前解释器。真实 Hub 下载与 venv 安装属于 §12.3 手动
烟测矩阵。
"""

import sys
from pathlib import Path

import pytest

from strange_uta_game.backend.application.ai_timing.models import (
    MANIFEST_NAME,
    ModelDownloadService,
    ModelFileEntry,
    ModelManifest,
    ModelRegistry,
    ModelRegistryError,
    filter_model_files,
    sha256_of_file,
    slugify_model_id,
)
from strange_uta_game.backend.application.ai_timing.runtime import (
    AiRuntimeError,
    AiRuntimeManager,
    RuntimeStatus,
)
from strange_uta_game.backend.application.ai_timing.settings import (
    AiTimingSettings,
    default_model_root,
    load_ai_timing_settings,
    resolve_model_root,
    save_ai_timing_settings,
)


class _FakeTransport:
    """内存假传输：可配置失败文件。"""

    def __init__(self, files=None, fail_on=None):
        self.files = files or {}  # filename -> bytes
        self.fail_on = fail_on or set()
        self.downloaded = []

    def list_files(self, repo_id, revision):
        return sorted((name, len(data)) for name, data in self.files.items())

    def download_file(
        self, repo_id, revision, filename, dest, *, expected_size, progress, cancel,
        expected_sha256=None,
    ):
        self.received_sha = getattr(self, "received_sha", {})
        self.received_sha[filename] = expected_sha256
        if filename in self.fail_on:
            raise ModelRegistryError(f"下载 {filename} 失败：模拟网络中断")
        if cancel():
            raise ModelRegistryError("已取消")
        dest.parent.mkdir(parents=True, exist_ok=True)
        part = dest.with_name(dest.name + ".part")
        part.write_bytes(self.files[filename])
        progress(100, f"完成 {filename}")
        part.replace(dest)
        self.downloaded.append(filename)


def _hf_files():
    return {
        "config.json": b'{"model_type": "wav2vec2"}',
        "model.safetensors": b"weights-bytes",
        "vocab.json": b'{"a": 1}',
        "tf_model.h5": b"excluded",
        ".gitattributes": b"excluded",
        "onnx/model.onnx": b"excluded",
    }


class TestSlugAndFilter:
    def test_slugify(self):
        assert slugify_model_id("NextFire/mms-300m-X") == "NextFire__mms-300m-X"
        assert slugify_model_id("a b/c") == "a_b__c"

    def test_filter_model_files(self):
        filtered = filter_model_files(
            sorted((k, len(v)) for k, v in _hf_files().items())
        )
        names = [n for n, _ in filtered]
        assert "model.safetensors" in names
        assert "config.json" in names
        assert "tf_model.h5" not in names
        assert ".gitattributes" not in names
        assert "onnx/model.onnx" not in names


class TestModelRegistry:
    def test_missing(self, tmp_path):
        registry = ModelRegistry(tmp_path)
        status = registry.validate("some/model")
        assert status.state == "missing"
        assert registry.resolve_model_path("some/model") is None

    def test_register_and_validate_ok(self, tmp_path):
        registry = ModelRegistry(tmp_path)
        registry.register(
            ModelManifest(model_id="a/b", provider="wav2vec2", revision="main")
        )
        status = registry.validate("a/b")
        assert status.state == "ok"
        assert status.model_dir == tmp_path / "a__b"
        assert registry.resolve_model_path("a/b") == tmp_path / "a__b"

    def test_manifest_corrupt_json(self, tmp_path):
        model_dir = tmp_path / "m__x"
        model_dir.mkdir()
        (model_dir / MANIFEST_NAME).write_text("not json", encoding="utf-8")
        status = ModelRegistry(tmp_path).validate("m/x")
        assert status.state == "incomplete"

    def test_file_missing_and_size_mismatch(self, tmp_path):
        registry = ModelRegistry(tmp_path)
        manifest = ModelManifest(
            model_id="a/b",
            provider="wav2vec2",
            revision="main",
            files=[ModelFileEntry(filename="model.safetensors", size=10, sha256="x")],
        )
        registry.register(manifest)
        status = registry.validate("a/b")
        assert status.state == "corrupt"
        assert "缺失" in status.message

        (registry.model_dir("a/b") / "model.safetensors").write_bytes(b"short")
        status = registry.validate("a/b")
        assert status.state == "corrupt"
        assert "大小不符" in status.message

    def test_deep_validation_detects_digest_mismatch(self, tmp_path):
        registry = ModelRegistry(tmp_path)
        model_dir = registry.model_dir("a/b")
        model_dir.mkdir(parents=True)
        data = b"payload"
        (model_dir / "model.safetensors").write_bytes(data)
        registry.register(
            ModelManifest(
                model_id="a/b",
                provider="wav2vec2",
                revision="main",
                files=[
                    ModelFileEntry(
                        filename="model.safetensors",
                        size=len(data),
                        sha256=sha256_of_file(model_dir / "model.safetensors"),
                    )
                ],
            )
        )
        assert registry.validate("a/b", deep=True).state == "ok"
        # 等长篡改：绕过大小校验，专测 sha256 深度校验
        (model_dir / "model.safetensors").write_bytes(b"qayload")
        status = registry.validate("a/b", deep=True)
        assert status.state == "corrupt"
        assert "校验失败" in status.message

    def test_clear_partial_downloads(self, tmp_path):
        registry = ModelRegistry(tmp_path)
        model_dir = registry.model_dir("a/b")
        model_dir.mkdir(parents=True)
        (model_dir / "x.part").write_bytes(b"1")
        (model_dir / "config.json").write_bytes(b"2")
        removed = registry.clear_partial_downloads("a/b")
        assert removed == 1
        assert not (model_dir / "x.part").exists()
        assert (model_dir / "config.json").is_file()

    def test_list_installed(self, tmp_path):
        registry = ModelRegistry(tmp_path)
        registry.register(
            ModelManifest(model_id="a/one", provider="wav2vec2", revision="main")
        )
        registry.register(
            ModelManifest(model_id="a/two", provider="mms_fa", revision="main")
        )
        ids = {m.model_id for m in registry.list_installed()}
        assert ids == {"a/one", "a/two"}


class TestModelDownloadService:
    def test_download_registers_manifest_atomically(self, tmp_path):
        registry = ModelRegistry(tmp_path)
        transport = _FakeTransport(files=_hf_files())
        service = ModelDownloadService(registry, transport)
        events = []
        target = service.download(
            "NextFire/demo",
            "wav2vec2",
            license_text="CC-BY-NC-SA-4.0",
            progress=lambda p, m: events.append((p, m)),
        )
        assert target == tmp_path / "NextFire__demo"
        assert (target / MANIFEST_NAME).is_file()
        assert (target / "model.safetensors").read_bytes() == b"weights-bytes"
        manifest = registry.read_manifest("NextFire/demo")
        assert manifest.license == "CC-BY-NC-SA-4.0"
        names = {f.filename for f in manifest.files}
        assert "tf_model.h5" not in names
        assert registry.validate("NextFire/demo").state == "ok"
        assert events[-1] == (100, "模型下载完成")
        # 幂等：已安装直接返回，不重复下载
        again = service.download("NextFire/demo", "wav2vec2")
        assert again == target
        assert transport.downloaded.count("model.safetensors") == 1

    def test_interrupted_download_not_registered(self, tmp_path):
        registry = ModelRegistry(tmp_path)
        transport = _FakeTransport(files=_hf_files(), fail_on={"model.safetensors"})
        service = ModelDownloadService(registry, transport)
        with pytest.raises(ModelRegistryError, match="模拟网络中断"):
            service.download("NextFire/demo", "wav2vec2")
        status = registry.validate("NextFire/demo")
        assert status.state == "incomplete"
        assert registry.resolve_model_path("NextFire/demo") is None
        assert not (registry.model_dir("NextFire/demo") / MANIFEST_NAME).exists()

    def test_retry_reuses_completed_files_and_registers_manifest(self, tmp_path):
        registry = ModelRegistry(tmp_path)
        transport = _FakeTransport(files=_hf_files(), fail_on={"model.safetensors"})
        service = ModelDownloadService(registry, transport)
        with pytest.raises(ModelRegistryError, match="模拟网络中断"):
            service.download("NextFire/demo", "wav2vec2")
        assert transport.downloaded == ["config.json"]

        transport.fail_on.clear()
        service.download("NextFire/demo", "wav2vec2")
        assert transport.downloaded.count("config.json") == 1
        assert registry.validate("NextFire/demo", deep=True).state == "ok"

    def test_retry_replaces_wrong_size_file(self, tmp_path):
        registry = ModelRegistry(tmp_path)
        target = registry.model_dir("NextFire/demo")
        target.mkdir(parents=True)
        (target / "config.json").write_bytes(b"truncated")
        transport = _FakeTransport(files=_hf_files())
        ModelDownloadService(registry, transport).download("NextFire/demo", "wav2vec2")
        assert "config.json" in transport.downloaded
        assert registry.validate("NextFire/demo", deep=True).state == "ok"

    def test_cancel_before_manifest(self, tmp_path):
        registry = ModelRegistry(tmp_path)
        transport = _FakeTransport(files=_hf_files())
        service = ModelDownloadService(registry, transport)
        calls = {"n": 0}

        def cancel():
            calls["n"] += 1
            return calls["n"] > 3  # 下载 1-2 个文件后取消

        with pytest.raises(ModelRegistryError, match="已取消"):
            service.download("NextFire/demo", "wav2vec2", cancel=cancel)
        assert not (registry.model_dir("NextFire/demo") / MANIFEST_NAME).exists()

    def test_empty_repo_rejected(self, tmp_path):
        registry = ModelRegistry(tmp_path)
        transport = _FakeTransport(files={".gitattributes": b"x"})
        service = ModelDownloadService(registry, transport)
        with pytest.raises(ModelRegistryError, match="没有可下载的文件"):
            service.download("NextFire/empty", "wav2vec2")

    def test_set_endpoint_forwards_to_supporting_transport(self):
        """ModelDownloadService.set_endpoint 把端点转发给支持动态换端点的
        transport（弹窗内改镜像后热更新，修复此前形同虚设的问题）。"""
        calls = []

        class _Supporting:
            def set_endpoint(self, endpoint):
                calls.append(endpoint)

        service = ModelDownloadService(ModelRegistry(Path("x")), _Supporting())
        service.set_endpoint("https://hf-mirror.com")
        assert calls == ["https://hf-mirror.com"]

    def test_set_endpoint_noop_for_non_supporting_transport(self):
        """transport 无 set_endpoint（旧/自定义）时静默跳过，不崩。"""
        service = ModelDownloadService(ModelRegistry(Path("x")), _FakeTransport())
        service.set_endpoint("https://hf-mirror.com")  # 不应抛


class TestHfHubTransportEndpoint:
    def test_default_endpoint_is_official(self):
        from strange_uta_game.backend.application.ai_timing.models import (
            HfHubTransport,
        )

        t = HfHubTransport(endpoint="")
        assert t._endpoint == "https://huggingface.co"

    def test_set_endpoint_switches_and_defaults(self):
        from strange_uta_game.backend.application.ai_timing.models import (
            HfHubTransport,
        )

        t = HfHubTransport(endpoint="")
        t.set_endpoint("https://hf-mirror.com")
        assert t._endpoint == "https://hf-mirror.com"
        # 空串回落官方源；末尾斜杠被去除（与构造行为一致）
        t.set_endpoint("https://example.org/")
        assert t._endpoint == "https://example.org"
        t.set_endpoint("")
        assert t._endpoint == "https://huggingface.co"



class TestRuntimeProbe:
    def test_probe_current_interpreter(self):
        status = AiRuntimeManager().probe()
        if status.available:
            pytest.skip("本机已具备完整对齐依赖，跳过缺失路径断言")
        assert not status.available
        assert "对齐" in status.message

    def test_probe_nonexistent_path(self, tmp_path):
        status = AiRuntimeManager().probe(str(tmp_path / "nope" / "python.exe"))
        assert not status.available
        assert "路径不存在" in status.message

    def test_summary(self):
        ok = RuntimeStatus(
            available=True,
            torch_version="2.9.0",
            transformers_version="4.44.0",
            cuda_available=True,
        )
        assert "CUDA" in ok.summary
        bad = RuntimeStatus(available=False, message="缺少对齐依赖（torch）")
        assert bad.summary == "缺少对齐依赖（torch）"


class TestRuntimeInstall:
    def _fake_venv(self, monkeypatch, tmp_path_factory):
        """把 venv.create 替换为只放置假 python.exe 的轻量实现。

        runtime.install 懒加载 venv（嵌入式 Python 没有 venv 模块，
        顶层 import 会让 worker 崩溃），因此这里注入 sys.modules 假模块。
        """
        import types

        def fake_create(target, **kwargs):
            target = Path(target)
            python = (
                target / "Scripts" / "python.exe"
                if sys.platform == "win32"
                else target / "bin" / "python"
            )
            python.parent.mkdir(parents=True, exist_ok=True)
            python.write_text("#fake", encoding="utf-8")

        fake_module = types.ModuleType("venv")
        fake_module.create = fake_create
        monkeypatch.setitem(sys.modules, "venv", fake_module)

    def test_install_with_injected_pip_runner(self, tmp_path, monkeypatch):
        self._fake_venv(monkeypatch, tmp_path)
        monkeypatch.setattr(
            AiRuntimeManager,
            "probe",
            lambda self, python_exe="", timeout_s=30.0: RuntimeStatus(
                available=True,
                python_path=python_exe,
                torch_version="2.9.0",
                transformers_version="4.44.0",
                cuda_available=False,
            ),
        )
        manager = AiRuntimeManager(pip_runner=lambda exe, args, on_line, cancel: 0)
        events = []
        status = manager.install(
            tmp_path / "rt", progress=lambda p, m: events.append((p, m))
        )
        assert status.available
        assert events[-1][1] == "运行环境就绪"

    def test_install_dry_run_totals_and_package_progress(
        self, tmp_path, monkeypatch
    ):
        """dry-run 包数预估生效；pip 行按包粒度推进并带包/分速度。

        回归：此前 dry-run 引用了未定义的 ``args``（UnboundLocalError 被
        静默吞掉），包数量预估从未生效，进度退化为逐行 +1。
        """
        self._fake_venv(monkeypatch, tmp_path)
        monkeypatch.setattr(
            AiRuntimeManager,
            "probe",
            lambda self, python_exe="", timeout_s=30.0: RuntimeStatus(
                available=True, python_path=str(python_exe)
            ),
        )
        import json

        def fake_runner(exe, args, on_line, cancel):
            if "--dry-run" in args:
                report = {
                    "install": [
                        {"download_info": {"archive_info": {"size": size}}}
                        for size in (100, 200, 300)
                    ]
                }
                path = Path(args[args.index("--report") + 1])
                path.write_text(json.dumps(report), encoding="utf-8")
                on_line("Collecting torch\n")
                on_line("Collecting torchaudio\n")
                return 0
            for line in (
                "Collecting torch\n",
                "Downloading torch-2.9.1-cp314.whl.metadata (3.2 kB)\n",
                "Downloading torch-2.9.1-cp314.whl (765.9 MB)\n",
                "Using cached soundfile-0.13.whl (1.2 MB)\n",
                "Downloading librosa-0.10.2.whl (3.5 MB)\n",
                "Successfully installed torch torchaudio soundfile\n",
            ):
                on_line(line)
            return 0

        events = []
        manager = AiRuntimeManager(pip_runner=fake_runner)
        status = manager.install(
            tmp_path / "rt", progress=lambda p, m: events.append((p, m))
        )
        assert status.available
        msgs = [m for _, m in events]
        assert any("共 3 个包" in m for m in msgs)
        fetch_msgs = [m for m in msgs if "获取依赖" in m]
        assert fetch_msgs and all("包/分" in m for m in fetch_msgs)
        # .metadata 行不推进计数：torch 大包是第 1 个，末尾到 3/3
        assert "获取依赖 1/3" in fetch_msgs[0]
        assert "获取依赖 3/3" in fetch_msgs[-1]
        assert any("Successfully installed" in m for m in msgs)
        assert events[-1][1] == "运行环境就绪"
        # 百分比单调不回退（解析阶段停在原地而非回落）
        pcts = [p for p, _ in events]
        assert pcts == sorted(pcts)

    def test_install_pip_failure_raises(self, tmp_path, monkeypatch):
        self._fake_venv(monkeypatch, tmp_path)
        manager = AiRuntimeManager(pip_runner=lambda exe, a, o, c: 3)
        with pytest.raises(AiRuntimeError, match="pip 返回码 3"):
            manager.install(tmp_path / "rt")

    def test_install_cancel_raises(self, tmp_path, monkeypatch):
        self._fake_venv(monkeypatch, tmp_path)
        manager = AiRuntimeManager(pip_runner=lambda exe, a, o, c: 0)
        with pytest.raises(AiRuntimeError, match="已取消"):
            manager.install(tmp_path / "rt", cancel=lambda: True)

    def test_install_uses_cuda_index_when_gpu_present(
        self, tmp_path, monkeypatch
    ):
        """检测到 NVIDIA GPU：走 PyTorch CUDA 索引 + -U（CPU 版原地升级）。

        回归：PyPI 的 Windows torch 默认 CPU-only wheel，此前安装器
        从不指定 CUDA 索引，装出来的环境 GPU 永远不可用。
        """
        self._fake_venv(monkeypatch, tmp_path)
        monkeypatch.setattr(
            AiRuntimeManager,
            "probe",
            lambda self, python_exe="", timeout_s=30.0: RuntimeStatus(
                available=True, python_path=str(python_exe)
            ),
        )
        import strange_uta_game.backend.application.ai_timing.runtime as rt

        monkeypatch.setattr(rt, "detect_nvidia_gpu", lambda: "RTX 4080")
        seen = {}

        def fake_runner(exe, args, on_line, cancel):
            seen.setdefault("args", args)
            return 0

        events = []
        manager = AiRuntimeManager(pip_runner=fake_runner)
        status = manager.install(
            tmp_path / "rt", progress=lambda p, m: events.append((p, m))
        )
        assert status.available
        args = seen["args"]
        i = args.index("--extra-index-url")
        assert args[i + 1] == rt.TORCH_CUDA_INDEX_URL
        assert "-U" in args
        # PyPI torch 版本可能高于 CUDA 索引：必须钉「版本+cu128 本地标签」
        # 才能命中 CUDA wheel（且不会被已装的同版本 CPU 变体视为已满足）
        pin = f"=={rt.TORCH_CUDA_VERSION}+{rt.TORCH_CUDA_TAG}"
        assert f"torch{pin}" in args
        assert f"torchaudio{pin}" in args
        assert "librosa==0.10.2.post1" in args  # 既有钉子不受影响
        assert any("CUDA 版" in m for _, m in events)
        # Scripts 目录 PATH 警告对内嵌 runtime 无意义，且会漏进弹窗
        # 底部状态行干扰用户
        assert "--no-warn-script-location" in args
        # 安装自动落日志（含会话头与进度行）
        log_file = tmp_path / "rt" / "install.log"
        assert log_file.is_file()
        text = log_file.read_text(encoding="utf-8")
        assert "安装会话开始" in text
        assert "安装完成" in text

    def test_install_cpu_defaults_to_aliyun_index(self, tmp_path, monkeypatch):
        """CPU 路线未指定镜像：pip 默认走阿里源（官方 PyPI 国内常超时）。"""
        self._fake_venv(monkeypatch, tmp_path)
        monkeypatch.setattr(
            AiRuntimeManager,
            "probe",
            lambda self, python_exe="", timeout_s=30.0: RuntimeStatus(
                available=True, python_path=str(python_exe)
            ),
        )
        import strange_uta_game.backend.application.ai_timing.runtime as rt

        monkeypatch.setattr(rt, "detect_nvidia_gpu", lambda: "")
        monkeypatch.setattr(rt, "_wmi_adapters", lambda: [])
        seen = {}

        def fake_runner(exe, args, on_line, cancel):
            seen.setdefault("args", args)
            return 0

        manager = AiRuntimeManager(pip_runner=fake_runner)
        manager.install(tmp_path / "rt")
        args = seen["args"]
        i = args.index("-i")
        assert args[i + 1] == rt.PIP_DEFAULT_INDEX

    def test_install_cpu_route_without_gpu(self, tmp_path, monkeypatch):
        """无 NVIDIA GPU：不加 CUDA 索引/-U，镜像参数不受影响。"""
        self._fake_venv(monkeypatch, tmp_path)
        monkeypatch.setattr(
            AiRuntimeManager,
            "probe",
            lambda self, python_exe="", timeout_s=30.0: RuntimeStatus(
                available=True, python_path=str(python_exe)
            ),
        )
        import strange_uta_game.backend.application.ai_timing.runtime as rt

        monkeypatch.setattr(rt, "detect_nvidia_gpu", lambda: "")
        monkeypatch.setattr(rt, "_wmi_adapters", lambda: [])
        seen = {}

        def fake_runner(exe, args, on_line, cancel):
            seen.setdefault("args", args)
            return 0

        events = []
        manager = AiRuntimeManager(pip_runner=fake_runner)
        manager.install(
            tmp_path / "rt",
            mirror="https://pypi.example/simple",
            progress=lambda p, m: events.append((p, m)),
        )
        args = seen["args"]
        assert "--extra-index-url" not in args
        assert "-U" not in args
        assert "-i" in args and "https://pypi.example/simple" in args
        assert any("CPU 版" in m for _, m in events)


class TestGpuDetection:
    @pytest.fixture(autouse=True)
    def _reset_gpu_detection(self, monkeypatch):
        """显卡检测有进程内缓存 + WMI 兜底：按用例复位并屏蔽真实 WMI，
        保证测试与宿主机是否有 NVIDIA 显卡无关。"""
        import strange_uta_game.backend.application.ai_timing.runtime as rt

        monkeypatch.setattr(rt, "_gpu_name_cache", None)
        monkeypatch.setattr(rt, "_wmi_cache", None)
        monkeypatch.setattr(rt, "_wmi_adapters", lambda: [])
        yield

    def test_detect_nvidia_gpu_parses_name(self, monkeypatch):
        import strange_uta_game.backend.application.ai_timing.runtime as rt

        class _C:
            returncode = 0
            stdout = "NVIDIA GeForce RTX 4080\n"

        monkeypatch.setattr(rt.subprocess, "run", lambda *a, **k: _C())
        assert rt.detect_nvidia_gpu() == "NVIDIA GeForce RTX 4080"

    def test_detect_no_gpu_returns_empty(self, monkeypatch):
        import strange_uta_game.backend.application.ai_timing.runtime as rt

        def _raise(*a, **k):
            raise OSError("nvidia-smi 不存在")

        monkeypatch.setattr(rt.subprocess, "run", _raise)
        assert rt.detect_nvidia_gpu() == ""

    def test_probe_fills_gpu_name_from_torch_or_sm(self, monkeypatch):
        """CUDA 可用时用 torch 的设备名；CPU 版环境退回 nvidia-smi。"""
        import strange_uta_game.backend.application.ai_timing.runtime as rt

        class _C:
            def __init__(self, stdout):
                self.returncode = 0
                self.stdout = stdout

        outputs = {
            "cuda": _C(
                '{"torch": "2.9.1+cu128", "cuda": true, '
                '"gpu": "NVIDIA GeForce RTX 4080", '
                '"transformers": "5.15.0"}'
            ),
            "cpu": _C(
                '{"torch": "2.9.1", "cuda": false, "gpu": "", '
                '"transformers": "5.15.0"}'
            ),
        }
        monkeypatch.setattr(
            rt.subprocess, "run", lambda *a, **k: outputs["cuda"]
        )
        manager = rt.AiRuntimeManager()
        status = manager.probe("")  # 空 = 当前解释器，跳过路径存在检查
        assert status.cuda_available
        assert status.gpu_name == "NVIDIA GeForce RTX 4080"

        monkeypatch.setattr(
            rt.subprocess, "run", lambda *a, **k: outputs["cpu"]
        )
        monkeypatch.setattr(rt, "detect_nvidia_gpu", lambda: "RTX 4080")
        status = manager.probe("")
        assert not status.cuda_available
        assert status.gpu_name == "RTX 4080"


class TestSettings:
    def test_roundtrip(self):
        store = {}

        def getter(path, default=None):
            cur = store
            for key in path.split("."):
                if isinstance(cur, dict) and key in cur:
                    cur = cur[key]
                else:
                    return default
            return cur

        def setter(path, value):
            keys = path.split(".")
            cur = store
            for key in keys[:-1]:
                cur = cur.setdefault(key, {})
            cur[keys[-1]] = value

        settings = AiTimingSettings(
            provider="mms_fa",
            device="cpu",
            download_mirror="https://hf-mirror.com",
            runtime_python="C:/rt/python.exe",
            skip_separation=True,
        )
        save_ai_timing_settings(setter, settings)
        loaded = load_ai_timing_settings(getter)
        assert loaded == settings
        # 软件级记忆：跳过人声分离随其它设置一起落盘/回读
        assert loaded.skip_separation is True

    def test_registry_retarget_moves_model_dir(self, tmp_path):
        """注册表原地换根：model_dir 跟随新根（弹窗改路径即时生效）。"""
        registry = ModelRegistry(tmp_path / "a")
        old_dir = registry.model_dir("NextFire/demo")
        registry.retarget(tmp_path / "b")
        assert registry.root == tmp_path / "b"
        assert registry.model_dir("NextFire/demo") == tmp_path / "b" / "NextFire__demo"
        assert old_dir != registry.model_dir("NextFire/demo")

    def test_embedded_model_root_respects_user_choice(self):
        """嵌入模式模型根：宿主统一目录为默认，但不覆盖用户显式选择
        （此前无条件覆盖导致嵌入模式改路径永远不生效）。"""
        from strange_uta_game.backend.application.ai_timing.settings import (
            resolve_effective_model_root as resolve,
        )

        host = "C:/Users/u/AppData/Roaming/Karaoke Studio/ai_models"
        # 未设置：宿主默认
        assert resolve(AiTimingSettings(), host) == Path(host)
        # 显式改过：用户优先
        chosen = AiTimingSettings(model_root="D:/my_models")
        assert resolve(chosen, host) == Path("D:/my_models")
        # 宿主未提供：SUG 自身口径
        empty = AiTimingSettings()
        assert resolve(empty, "") == resolve_model_root(empty)

    def test_embedded_cache_root_respects_user_choice(self):
        from strange_uta_game.backend.application.ai_timing.settings import (
            resolve_effective_cache_root as resolve,
        )

        host = "C:/Users/u/AppData/Roaming/Karaoke Studio/ai_timing"
        assert resolve(AiTimingSettings(), host) == Path(host)
        chosen = AiTimingSettings(ai_cache_root="E:/ai_cache")
        assert resolve(chosen, host) == Path("E:/ai_cache")
        # 双空：默认 .cache 口径
        from strange_uta_game.backend.application.ai_timing.vocals import (
            default_ai_cache_root,
        )

        assert resolve(AiTimingSettings(), "") == default_ai_cache_root()

    def test_defaults_when_empty(self):
        loaded = load_ai_timing_settings(lambda path, default: default)
        assert loaded == AiTimingSettings()
        assert loaded.provider == "wav2vec2"
        assert loaded.tail_snap is True
        assert loaded.skip_separation is False

    def test_resolve_model_root_explicit(self, tmp_path):
        settings = AiTimingSettings(model_root=str(tmp_path))
        assert resolve_model_root(settings) == tmp_path

    def test_default_root_not_in_cache(self):
        from strange_uta_game.app_dirs import cache_dir

        root = default_model_root()
        assert root.name == "ai_models"
        assert cache_dir() not in root.parents  # 模型不放自动清理目录


class TestStreamingTransport:
    """HfHubTransport 直连流式下载（本地 http.server，离线）。"""

    def _serve(self, tmp_path):
        import http.server
        import threading

        payload = tmp_path / "blob.bin"
        payload.write_bytes(b"x" * 300_000)
        handler = type(
            "H",
            (http.server.SimpleHTTPRequestHandler,),
            {"log_message": lambda *a: None, "translate_path": lambda s, p: str(payload)},
        )
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        return server, f"http://127.0.0.1:{server.server_address[1]}/blob.bin"

    def test_progress_and_atomic_complete(self, tmp_path):
        from strange_uta_game.backend.application.ai_timing.models import (
            HfHubTransport,
        )

        server, url = self._serve(tmp_path)
        try:
            transport = HfHubTransport(endpoint=url.rsplit("/", 1)[0])
            dest = tmp_path / "out" / "blob.bin"
            percents = []
            transport.download_file(
                "repo",
                "rev",
                "blob.bin",
                dest,
                expected_size=300_000,
                progress=lambda p, m: percents.append(p),
                cancel=lambda: False,
            )
            assert dest.stat().st_size == 300_000
            assert not dest.with_name(dest.name + ".part").exists()
            assert percents and percents[-1] == 100
            assert percents[0] < percents[-1]
        finally:
            server.shutdown()

    def test_cancel_midstream_keeps_part(self, tmp_path):
        from strange_uta_game.backend.application.ai_timing.models import (
            HfHubTransport,
        )

        server, url = self._serve(tmp_path)
        try:
            transport = HfHubTransport(endpoint=url.rsplit("/", 1)[0])
            dest = tmp_path / "out" / "blob.bin"
            calls = {"n": 0}

            def cancel():
                calls["n"] += 1
                return calls["n"] > 1  # 收到首块后取消

            with pytest.raises(ModelRegistryError, match="已取消"):
                transport.download_file(
                    "repo",
                    "rev",
                    "blob.bin",
                    dest,
                    expected_size=300_000,
                    progress=lambda p, m: None,
                    cancel=cancel,
                )
            part = dest.with_name(dest.name + ".part")
            assert part.is_file() and 0 < part.stat().st_size < 300_000
        finally:
            server.shutdown()

    def test_resume_from_part(self, tmp_path):
        from strange_uta_game.backend.application.ai_timing.models import (
            HfHubTransport,
        )

        server, url = self._serve(tmp_path)
        try:
            transport = HfHubTransport(endpoint=url.rsplit("/", 1)[0])
            dest = tmp_path / "out" / "blob.bin"
            part = dest.with_name(dest.name + ".part")
            part.parent.mkdir(parents=True, exist_ok=True)
            part.write_bytes(b"x" * 100_000)  # 预置断点
            transport.download_file(
                "repo",
                "rev",
                "blob.bin",
                dest,
                expected_size=300_000,
                progress=lambda p, m: None,
                cancel=lambda: False,
            )
            assert dest.stat().st_size == 300_000  # 续传补齐
        finally:
            server.shutdown()

    def test_resume_with_known_sha_and_matching_prefix(self, tmp_path):
        """G6：给出远端 sha256 且 .part 前缀与远端一致 → 正常续传。"""
        import hashlib

        from strange_uta_game.backend.application.ai_timing.models import (
            HfHubTransport,
        )

        server, url = self._serve(tmp_path)
        try:
            transport = HfHubTransport(endpoint=url.rsplit("/", 1)[0])
            dest = tmp_path / "out" / "blob.bin"
            part = dest.with_name(dest.name + ".part")
            part.parent.mkdir(parents=True, exist_ok=True)
            part.write_bytes(b"x" * 100_000)
            transport.download_file(
                "repo",
                "rev",
                "blob.bin",
                dest,
                expected_size=300_000,
                progress=lambda p, m: None,
                cancel=lambda: False,
                expected_sha256=hashlib.sha256(b"x" * 300_000).hexdigest(),
            )
            assert dest.read_bytes() == b"x" * 300_000
        finally:
            server.shutdown()

    def test_resume_prefix_mismatch_discards_part(self, tmp_path):
        """G6：.part 前缀与远端不符（旧版本残留）→ 丢弃断点重下，
        否则拼接出 Z…Z + x…x 的损坏文件。"""
        import hashlib

        from strange_uta_game.backend.application.ai_timing.models import (
            HfHubTransport,
        )

        server, url = self._serve(tmp_path)
        try:
            transport = HfHubTransport(endpoint=url.rsplit("/", 1)[0])
            dest = tmp_path / "out" / "blob.bin"
            part = dest.with_name(dest.name + ".part")
            part.parent.mkdir(parents=True, exist_ok=True)
            part.write_bytes(b"Z" * 100_000)
            transport.download_file(
                "repo",
                "rev",
                "blob.bin",
                dest,
                expected_size=300_000,
                progress=lambda p, m: None,
                cancel=lambda: False,
                expected_sha256=hashlib.sha256(b"x" * 300_000).hexdigest(),
            )
            assert dest.read_bytes() == b"x" * 300_000
        finally:
            server.shutdown()

    def test_resume_oversized_part_discarded(self, tmp_path):
        """G6：.part 比目标文件还大 → 不是本文件的断点，丢弃重下。"""
        from strange_uta_game.backend.application.ai_timing.models import (
            HfHubTransport,
        )

        server, url = self._serve(tmp_path)
        try:
            transport = HfHubTransport(endpoint=url.rsplit("/", 1)[0])
            dest = tmp_path / "out" / "blob.bin"
            part = dest.with_name(dest.name + ".part")
            part.parent.mkdir(parents=True, exist_ok=True)
            part.write_bytes(b"Z" * 500_000)
            transport.download_file(
                "repo",
                "rev",
                "blob.bin",
                dest,
                expected_size=300_000,
                progress=lambda p, m: None,
                cancel=lambda: False,
            )
            assert dest.read_bytes() == b"x" * 300_000
        finally:
            server.shutdown()


class TestSharedRuntimeInstall:
    """方案 B：向宿主托管 Runtime 增量安装（不建 venv、不装 torch）。"""

    def _fake_managed_python(self, tmp_path):
        exe = tmp_path / "managed" / "python.exe"
        exe.parent.mkdir(parents=True, exist_ok=True)
        exe.write_text("#fake", encoding="utf-8")
        return str(exe)

    def test_detect_torch_build_parses_variants(self, monkeypatch):
        import strange_uta_game.backend.application.ai_timing.runtime as rt

        class _C:
            def __init__(self, stdout="", rc=0):
                self.returncode = rc
                self.stdout = stdout

        cases = {
            "2.7.1+cu128\n": ("2.7.1", "cu128"),
            "2.7.1\n": ("2.7.1", "cpu"),
            "2.13.0+cpu\n": ("2.13.0", "cpu"),
        }
        for stdout, expected in cases.items():
            monkeypatch.setattr(
                rt.subprocess, "run", lambda *a, _s=stdout, **k: _C(_s)
            )
            assert rt.detect_torch_build("C:/fake/python.exe") == expected
        # torch 不可导入 → None
        monkeypatch.setattr(
            rt.subprocess, "run", lambda *a, **k: _C(rc=1)
        )
        assert rt.detect_torch_build("C:/fake/python.exe") is None

    def test_install_shared_pins_matching_torchaudio_without_torch(
        self, tmp_path, monkeypatch
    ):
        exe = self._fake_managed_python(tmp_path)
        monkeypatch.setattr(
            AiRuntimeManager,
            "probe",
            lambda self, python_exe="", timeout_s=30.0: RuntimeStatus(
                available=True, python_path=str(python_exe)
            ),
        )
        import strange_uta_game.backend.application.ai_timing.runtime as rt

        monkeypatch.setattr(
            rt, "detect_torch_build", lambda exe: ("2.7.1", "cu128")
        )
        seen = {}

        def fake_runner(python, args, on_line, cancel):
            seen.setdefault("args", list(args))
            seen.setdefault("python", str(python))
            return 0

        events = []
        manager = AiRuntimeManager(pip_runner=fake_runner)
        status = manager.install_shared(
            exe,
            mirror="https://pypi.example/simple",
            progress=lambda p, m: events.append((p, m)),
        )
        assert status.available and status.python_path == exe
        args = seen["args"]
        # torchaudio 与 torch 同版本同变体；torch 本身绝不安装
        assert "torchaudio==2.7.1+cu128" in args
        i = args.index("--extra-index-url")
        assert args[i + 1] == "https://download.pytorch.org/whl/cu128"
        assert "-i" in args and "https://pypi.example/simple" in args
        assert "torch" not in args and "torch==2.7.1+cu128" not in args
        assert "transformers==5.15.0" in args and "librosa==0.10.2.post1" in args
        assert any("增量" in m or "复用" in m for _, m in events)
        assert events[-1][1] == "运行环境就绪"

    def test_install_shared_defaults_to_aliyun_index(
        self, tmp_path, monkeypatch
    ):
        """增量安装未指定镜像：pip 默认走阿里源；pytorch 索引仍以
        --extra-index-url 附加（+cu128 本地标签只在官方索引）。"""
        exe = self._fake_managed_python(tmp_path)
        monkeypatch.setattr(
            AiRuntimeManager,
            "probe",
            lambda self, python_exe="", timeout_s=30.0: RuntimeStatus(
                available=True, python_path=str(python_exe)
            ),
        )
        import strange_uta_game.backend.application.ai_timing.runtime as rt

        monkeypatch.setattr(
            rt, "detect_torch_build", lambda exe: ("2.7.1", "cu128")
        )
        seen = {}

        def fake_runner(python, args, on_line, cancel):
            seen.setdefault("args", list(args))
            return 0

        manager = AiRuntimeManager(pip_runner=fake_runner)
        manager.install_shared(exe)
        args = seen["args"]
        i = args.index("-i")
        assert args[i + 1] == rt.PIP_DEFAULT_INDEX
        j = args.index("--extra-index-url")
        assert args[j + 1] == "https://download.pytorch.org/whl/cu128"

    def test_install_shared_notifies_runtime_changed_hook(
        self, tmp_path, monkeypatch
    ):
        """方案 B 配套：增量装完后必须通知宿主重登记清单——pip 动过
        共用包（librosa 降级等），不通知的话宿主下次启动报
        「文件缺失或损坏」。钩子异常不影响安装结果。"""
        exe = self._fake_managed_python(tmp_path)
        monkeypatch.setattr(
            AiRuntimeManager,
            "probe",
            lambda self, python_exe="", timeout_s=30.0: RuntimeStatus(
                available=True, python_path=str(python_exe)
            ),
        )
        import strange_uta_game.backend.application.ai_timing.runtime as rt

        monkeypatch.setattr(
            rt, "detect_torch_build", lambda exe: ("2.7.1", "cu128")
        )
        calls = []

        def fake_runner(python, args, on_line, cancel):
            return 0

        manager = AiRuntimeManager(pip_runner=fake_runner)
        manager.set_runtime_changed_hook(lambda: calls.append(1))
        status = manager.install_shared(exe)
        assert status.available
        assert calls == [1]

        # 钩子抛异常：安装结果不受影响，钩子失败被吞
        def boom():
            raise RuntimeError("host unavailable")

        manager2 = AiRuntimeManager(pip_runner=fake_runner)
        manager2.set_runtime_changed_hook(boom)
        assert manager2.install_shared(exe).available

        # 未注册钩子（standalone）：正常完成
        manager3 = AiRuntimeManager(pip_runner=fake_runner)
        assert manager3.install_shared(exe).available

    def test_install_shared_without_torch_raises(self, tmp_path, monkeypatch):
        exe = self._fake_managed_python(tmp_path)
        import strange_uta_game.backend.application.ai_timing.runtime as rt

        monkeypatch.setattr(rt, "detect_torch_build", lambda exe: None)
        manager = AiRuntimeManager(pip_runner=lambda *a: 0)
        with pytest.raises(AiRuntimeError, match="PyTorch"):
            manager.install_shared(exe)

    def test_install_shared_missing_interpreter_raises(self, tmp_path):
        manager = AiRuntimeManager(pip_runner=lambda *a: 0)
        with pytest.raises(AiRuntimeError, match="不存在"):
            manager.install_shared(str(tmp_path / "nope" / "python.exe"))

    def test_torchaudio_pin_keeps_local_tag_only_for_cuda(self):
        """CPU 钉公共版本，CUDA 钉本地标签。

        回归：宿主 torch=2.13.0+cpu 时旧实现钉 torchaudio==2.13.0+cpu，
        PyPI 的 torchaudio 发行版本只有 2.13.0，pytorch 官方索引又停在
        2.11.0，两处都无候选 → pip 返回 1。
        """
        import strange_uta_game.backend.application.ai_timing.runtime as rt

        assert rt.torchaudio_pin("2.13.0", "cpu") == "torchaudio==2.13.0"
        assert rt.torchaudio_pin("2.11.0", "cu128") == "torchaudio==2.11.0+cu128"

    def test_install_shared_cpu_runtime_does_not_pin_local_tag(
        self, tmp_path, monkeypatch
    ):
        exe = self._fake_managed_python(tmp_path)
        monkeypatch.setattr(
            AiRuntimeManager,
            "probe",
            lambda self, python_exe="", timeout_s=30.0: RuntimeStatus(
                available=True, python_path=str(python_exe)
            ),
        )
        import strange_uta_game.backend.application.ai_timing.runtime as rt

        monkeypatch.setattr(
            rt, "detect_torch_build", lambda exe: ("2.13.0", "cpu")
        )
        seen = []

        def fake_runner(python, args, on_line, cancel):
            seen.append(list(args))
            return 0

        AiRuntimeManager(pip_runner=fake_runner).install_shared(exe)
        args = seen[0]
        assert "torchaudio==2.13.0" in args
        assert "torchaudio==2.13.0+cpu" not in args
        # 索引仍按 torch 变体追加（cpu 索引 + 默认 PyPI 镜像）
        j = args.index("--extra-index-url")
        assert args[j + 1] == "https://download.pytorch.org/whl/cpu"

    def test_pip_failure_includes_output_tail_in_error_and_log(
        self, tmp_path, monkeypatch
    ):
        """pip 返回非 0：错误消息与安装日志都要带 pip 末尾 ERROR 行。

        回归：旧实现只抛「依赖安装失败（pip 返回码 1）」，用户拿不到
        「No matching distribution」这类定位信息。
        """
        exe = self._fake_managed_python(tmp_path)
        import strange_uta_game.backend.application.ai_timing.runtime as rt

        monkeypatch.setattr(
            rt, "detect_torch_build", lambda exe: ("2.13.0", "cpu")
        )

        def fake_runner(python, args, on_line, cancel):
            on_line("Collecting torchaudio==2.13.0+cpu\n")
            on_line(
                "ERROR: Could not find a version that satisfies the "
                "requirement torchaudio==2.13.0+cpu\n"
            )
            on_line(
                "ERROR: No matching distribution found for "
                "torchaudio==2.13.0+cpu\n"
            )
            return 1

        manager = AiRuntimeManager(pip_runner=fake_runner)
        with pytest.raises(AiRuntimeError) as excinfo:
            manager.install_shared(exe)
        message = str(excinfo.value)
        assert "pip 返回码 1" in message
        assert "No matching distribution found" in message
        log_text = (tmp_path / "install.log").read_text(encoding="utf-8")
        assert "pip 安装失败（返回码 1）" in log_text
        assert "No matching distribution found" in log_text

    def test_newest_available_version_parses_pip_error(self):
        import strange_uta_game.backend.application.ai_timing.runtime as rt

        tail = [
            "ERROR: Could not find a version that satisfies the requirement "
            "torchaudio==2.13.0 (from versions: 2.6.0, 2.6.0+cpu, 2.7.0, "
            "2.7.0+cpu, 2.11.0, 2.11.0+cpu)"
        ]
        assert rt.newest_available_version(tail, "torchaudio") == "2.11.0"
        assert rt.newest_available_version(tail, "torch") is None
        # 只有本地标签候选时也按公共版本比较
        tail_local = [
            "ERROR: Could not find a version that satisfies the requirement "
            "torchaudio==9.9.9 (from versions: 2.10.0+cpu, 2.11.0+cpu)"
        ]
        assert rt.newest_available_version(tail_local, "torchaudio") == "2.11.0"

    def test_install_shared_installs_newest_torchaudio_without_touching_torch(
        self, tmp_path, monkeypatch
    ):
        """torch 比最新 torchaudio 还新：只补 torchaudio，不动 torch。

        实测场景：工作台 torch=2.13.0+cpu，官方 torchaudio 最高
        2.11.0——钉 2.13.0 在任何索引都无候选。torchaudio 2.11 起已与
        torch 解耦（wheel 不声明 torch 依赖），因此装最新 torchaudio
        即可，不应把工作台的共享 torch 降级（省一次 200MB/3GB 重下）。
        """
        exe = self._fake_managed_python(tmp_path)
        monkeypatch.setattr(
            AiRuntimeManager,
            "probe",
            lambda self, python_exe="", timeout_s=30.0: RuntimeStatus(
                available=True, python_path=str(python_exe)
            ),
        )
        import strange_uta_game.backend.application.ai_timing.runtime as rt

        monkeypatch.setattr(
            rt, "detect_torch_build", lambda exe: ("2.13.0", "cpu")
        )
        calls = []

        def fake_runner(python, args, on_line, cancel):
            calls.append(list(args))
            if "torchaudio==2.11.0" in args:
                on_line("Successfully installed torchaudio-2.11.0\n")
                return 0
            on_line(
                "ERROR: Could not find a version that satisfies the "
                "requirement torchaudio==2.13.0 (from versions: 2.6.0, "
                "2.6.0+cpu, 2.7.0, 2.7.0+cpu, 2.8.0, 2.8.0+cpu, 2.9.0, "
                "2.9.0+cpu, 2.9.1, 2.9.1+cpu, 2.10.0, 2.10.0+cpu, "
                "2.11.0, 2.11.0+cpu)\n"
            )
            on_line(
                "ERROR: No matching distribution found for "
                "torchaudio==2.13.0\n"
            )
            return 1

        events = []
        status = AiRuntimeManager(pip_runner=fake_runner).install_shared(
            exe, progress=lambda p, m: events.append((p, m))
        )
        assert status.available
        fallback = [args for args in calls if "torchaudio==2.11.0" in args]
        assert fallback, calls
        # 关键：回退不包含任何 torch 版本钉子（共享 torch 保持 2.13）
        assert not any(
            str(a).startswith("torch==") for a in fallback[0]
        ), fallback[0]
        assert not any("torch==2.11.0" in a for a in fallback)
        assert any(
            "改用最新版 torchaudio 2.11.0" in m for _, m in events
        )
        log_text = (tmp_path / "install.log").read_text(encoding="utf-8")
        assert "改用最新版 torchaudio 2.11.0" in log_text

    def test_torchaudio_fallback_keeps_cuda_tag(self):
        import strange_uta_game.backend.application.ai_timing.runtime as rt

        exc = rt.PipInstallError(
            "依赖安装失败（pip 返回码 1）",
            returncode=1,
            tail=[
                "ERROR: Could not find a version that satisfies the "
                "requirement torchaudio==2.13.0+cu128 (from versions: "
                "2.10.0+cu128, 2.11.0+cu128)"
            ],
        )
        fallback = rt.torchaudio_fallback_requirements(
            exc, "2.13.0", "cu128"
        )
        assert fallback is not None
        version, requirements, replaces_torch = fallback
        assert version == "2.11.0"
        assert not replaces_torch
        assert "torchaudio==2.11.0+cu128" in requirements
        assert not any(str(r).startswith("torch==") for r in requirements)

    def test_torchaudio_fallback_aligns_old_pair(self):
        """<2.11 的 torchaudio 仍与 torch 强绑定：只能成对对齐。"""
        import strange_uta_game.backend.application.ai_timing.runtime as rt

        exc = rt.PipInstallError(
            "依赖安装失败（pip 返回码 1）",
            returncode=1,
            tail=[
                "ERROR: Could not find a version that satisfies the "
                "requirement torchaudio==2.9.1 (from versions: 2.9.0, "
                "2.10.0)"
            ],
        )
        fallback = rt.torchaudio_fallback_requirements(exc, "2.11.0", "cpu")
        assert fallback is not None
        version, requirements, replaces_torch = fallback
        assert (version, replaces_torch) == ("2.10.0", True)
        assert "torch==2.10.0" in requirements
        assert "torchaudio==2.10.0" in requirements
        # 没有更旧的版本可退：不猜
        assert (
            rt.torchaudio_fallback_requirements(exc, "2.10.0", "cpu") is None
        )


class TestPortableRuntimePath:
    """runtime_python 相对路径持久化：基准目录内收相对，读回展开。"""

    def test_relativize_resolve_roundtrip(self, tmp_path, monkeypatch):
        from strange_uta_game.backend.application.ai_timing import settings as st

        monkeypatch.setattr(st, "portable_base_dir", lambda: tmp_path)
        exe = tmp_path / "ai_runtime" / "Scripts" / "python.exe"
        rel = st.relativize_runtime_python(str(exe))
        assert not Path(rel).is_absolute()
        assert st.resolve_runtime_python(rel) == str(exe)

        outside = "C:/elsewhere/python.exe"
        assert st.relativize_runtime_python(outside) == outside
        assert st.resolve_runtime_python(outside) == outside
        assert st.resolve_runtime_python("") == ""

    def test_save_load_roundtrip(self, tmp_path, monkeypatch):
        from strange_uta_game.backend.application.ai_timing import settings as st

        monkeypatch.setattr(st, "portable_base_dir", lambda: tmp_path)
        exe = tmp_path / "ai_runtime" / "Scripts" / "python.exe"
        store = {}
        st.save_ai_timing_settings(
            lambda p, v: store.__setitem__(p, v),
            AiTimingSettings(runtime_python=str(exe)),
        )
        stored = store["ai_timing.runtime_python"]
        assert not Path(stored).is_absolute()  # 持久化为相对
        loaded = st.load_ai_timing_settings(
            lambda p, d=None: store.get(p, d)
        )
        assert loaded.runtime_python == str(exe)  # 读回展开为绝对


class TestReleaseVariant:
    """分支 B：release 变体选择与契约 URL。"""

    @pytest.fixture(autouse=True)
    def _hermetic_detection(self, monkeypatch):
        """驱动判定有 WMI 兜底与进程内缓存：屏蔽真实 WMI 并复位缓存，
        用例只考察 nvidia-smi 输出的解析。"""
        import strange_uta_game.backend.application.ai_timing.runtime as rt

        monkeypatch.setattr(rt, "_gpu_name_cache", None)
        monkeypatch.setattr(rt, "_wmi_cache", None)
        monkeypatch.setattr(rt, "_wmi_adapters", lambda: [])
        yield

    def test_driver_gate_parsing(self, monkeypatch):
        import strange_uta_game.backend.application.ai_timing.runtime as rt

        class _C:
            def __init__(self, stdout, rc=0):
                self.stdout = stdout
                self.returncode = rc

        monkeypatch.setattr(
            rt.subprocess, "run", lambda *a, **k: _C("570.80\n")
        )
        assert rt.nvidia_driver_supports_cu128() is True
        monkeypatch.setattr(
            rt.subprocess, "run", lambda *a, **k: _C("560.12\n")
        )
        assert rt.nvidia_driver_supports_cu128() is False
        monkeypatch.setattr(
            rt.subprocess, "run", lambda *a, **k: _C("", rc=1)
        )
        assert rt.nvidia_driver_supports_cu128() is False

    def test_variant_routing(self, monkeypatch):
        import strange_uta_game.backend.application.ai_timing.runtime as rt

        monkeypatch.setattr(rt, "detect_nvidia_gpu", lambda: "RTX 5080")
        monkeypatch.setattr(rt, "nvidia_driver_supports_cu128", lambda: True)
        assert rt.release_variant_for_host() == rt.RUNTIME_VARIANT_CUDA
        monkeypatch.setattr(rt, "nvidia_driver_supports_cu128", lambda: False)
        assert rt.release_variant_for_host() == rt.RUNTIME_VARIANT_CPU
        monkeypatch.setattr(rt, "detect_nvidia_gpu", lambda: "")
        assert rt.release_variant_for_host() == rt.RUNTIME_VARIANT_CPU

    def test_manifest_url_shape(self):
        import strange_uta_game.backend.application.ai_timing.runtime as rt

        url = rt.release_manifest_url("windows-cu128")
        assert rt.RUNTIME_RELEASE_REPO in url
        assert rt.RUNTIME_RELEASE_TAG in url
        assert url.endswith(
            "KaraokeStudio-PyMSS-windows-cu128-v2.0.18-r1.json"
        )

    def test_safe_extract_path(self, tmp_path):
        from strange_uta_game.backend.application.ai_timing.runtime import (
            _safe_extract_path,
        )

        ok = _safe_extract_path(tmp_path, "runtime/python.exe")
        assert ok == (tmp_path / "runtime" / "python.exe").resolve()
        assert _safe_extract_path(tmp_path, "../escape") is None
        assert _safe_extract_path(tmp_path, "C:/abs") is None
        assert _safe_extract_path(tmp_path, "") is None


class TestInstallFromRelease:
    """分支 B：托管底座下载安装的离线全流程。"""

    @pytest.fixture(autouse=True)
    def _hermetic_detection(self, monkeypatch):
        """变体判定/显卡探测全部离线：屏蔽真实 WMI 与缓存。"""
        import strange_uta_game.backend.application.ai_timing.runtime as rt

        monkeypatch.setattr(rt, "_gpu_name_cache", None)
        monkeypatch.setattr(rt, "_wmi_cache", None)
        monkeypatch.setattr(rt, "_wmi_adapters", lambda: [])
        yield

    def _fixture(self, tmp_path):
        import hashlib
        import io
        import zipfile

        payload = tmp_path / "fixture"
        (payload / "runtime").mkdir(parents=True)
        (payload / "runtime" / "python.exe").write_text(
            "#fake-python", encoding="utf-8"
        )
        (payload / "manifests").mkdir()
        (payload / "manifests" / "installed.json").write_text(
            "{}", encoding="utf-8"
        )
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            # KS 契约（separation/runtime.py _safe_member）：底座 zip 条目
            # 与 files[].path 均带 runtime/ 前缀（真实 release 实测）
            zf.write(
                payload / "runtime" / "python.exe", "runtime/python.exe"
            )
            zf.write(
                payload / "manifests" / "installed.json",
                "runtime/manifests/installed.json",
            )
        data = buf.getvalue()
        part_file = tmp_path / "runtime.zip.001"
        part_file.write_bytes(data)
        wheel_file = tmp_path / "torch-2.7.1+cpu.whl"
        wheel_file.write_bytes(b"FAKEWHEEL" * 100)

        def _sha(p):
            return hashlib.sha256(Path(p).read_bytes()).hexdigest()

        manifest = {
            "schema": 1,
            "pymss_version": "2.0.18",
            "runtime_version": "1",
            "archive": {
                "parts": [
                    {
                        "url": "http://fixture/part1",
                        "size": len(data),
                        "sha256": _sha(part_file),
                    }
                ]
            },
            "files": [
                {
                    "path": "runtime/python.exe",
                    "size": len("#fake-python"),
                    "sha256": "",
                },
                {
                    "path": "runtime/manifests/installed.json",
                    "size": 2,
                    "sha256": "",
                },
            ],
            "torch": {
                "version": "2.7.1",
                "wheel": {
                    "filename": "torch-2.7.1+cpu.whl",
                    "url": "http://fixture/wheel",
                    "size": wheel_file.stat().st_size,
                    "sha256": _sha(wheel_file),
                },
            },
        }
        return manifest, {
            "http://fixture/part1": part_file,
            "http://fixture/wheel": wheel_file,
        }

    def test_full_offline_flow(self, tmp_path, monkeypatch):
        import shutil

        import strange_uta_game.backend.application.ai_timing.runtime as rt

        manifest, url_map = self._fixture(tmp_path)
        target = tmp_path / "rt"

        def _fake_download(url, dest, **kwargs):
            shutil.copyfile(url_map[url], dest)

        monkeypatch.setattr(rt, "_download_verified", _fake_download)
        monkeypatch.setattr(rt, "detect_nvidia_gpu", lambda: "")
        monkeypatch.setattr(
            rt, "release_variant_for_host", lambda: rt.RUNTIME_VARIANT_CPU
        )
        monkeypatch.setattr(
            rt, "detect_torch_build", lambda exe: ("2.7.1", "cpu")
        )
        monkeypatch.setattr(
            AiRuntimeManager,
            "probe",
            lambda self, python_exe="", timeout_s=30.0: RuntimeStatus(
                available=True, python_path=str(python_exe)
            ),
        )
        seen = {}

        def fake_runner(python, args, on_line, cancel):
            seen.setdefault("calls", []).append((str(python), list(args)))
            on_line("Successfully installed torch\n")
            return 0

        manager = AiRuntimeManager(pip_runner=fake_runner)
        events = []
        status = manager.install_from_release(
            target,
            manifest_fetch=lambda v, proxy="": manifest,
            progress=lambda p, m: events.append((p, m)),
        )
        assert status.available
        assert (target / "runtime" / "python.exe").is_file()
        # 回归：KS 契约条目带 runtime/ 前缀，搬运只取 payload/runtime，
        # 不得出现 target/runtime/runtime 双重前缀
        assert not (target / "runtime" / "runtime").exists()
        # 成功后 staging（底座分卷 + torch wheel 缓存）必须清理
        assert not (target / "staging").exists()
        calls = seen["calls"]
        # torch wheel 安装（本地 wheel 路径进 pip 参数）
        assert any(
            any("torch-2.7.1+cpu.whl" in str(x) for x in args)
            for _, args in calls
        )
        # AI 增量：torchaudio 与探测到的 torch 版本/变体配对（CPU 变体
        # 不钉 +cpu 本地标签，见 torchaudio_pin）
        assert any("torchaudio==2.7.1" in args for _, args in calls)
        assert not any("torchaudio==2.7.1+cpu" in args for _, args in calls)
        assert events[-1][1] == "运行环境就绪"
        assert any("CPU 版托管运行环境" in m for _, m in events)
        # 安装日志：单会话头（install_shared 复用外层日志），含关键进度
        log_text = (target / "install.log").read_text(encoding="utf-8")
        assert log_text.count("安装会话开始") == 1
        assert "运行环境就绪" in log_text

    def test_open_install_log_and_throttled_progress(self, tmp_path):
        """日志助手：会话追加 + 进度包装限噪（消息变化立即记）。"""
        from strange_uta_game.backend.application.ai_timing.runtime import (
            open_install_log,
            wrap_progress_with_log,
        )

        log = open_install_log(tmp_path)
        log("hello")
        seen = []
        wrapped = wrap_progress_with_log(lambda p, m: seen.append((p, m)), log)
        wrapped(5, "同消息")  # 消息变化 → 记录
        wrapped(6, "同消息")  # 2 秒内同消息 → 不记录
        wrapped(7, "新消息")  # 消息变化 → 记录
        assert seen == [(5, "同消息"), (6, "同消息"), (7, "新消息")]
        text = (tmp_path / "install.log").read_text(encoding="utf-8")
        assert "安装会话开始" in text
        assert "hello" in text
        assert text.count("同消息") == 1
        assert "新消息" in text

    def test_existing_runtime_skips_download(self, tmp_path, monkeypatch):
        import strange_uta_game.backend.application.ai_timing.runtime as rt

        target = tmp_path / "rt"
        (target / "runtime").mkdir(parents=True)
        (target / "runtime" / "python.exe").write_text(
            "#fake", encoding="utf-8"
        )
        monkeypatch.setattr(
            AiRuntimeManager,
            "probe",
            lambda self, python_exe="", timeout_s=30.0: RuntimeStatus(
                available=True, python_path=str(python_exe)
            ),
        )
        monkeypatch.setattr(
            rt, "detect_torch_build", lambda exe: ("2.7.1", "cpu")
        )
        monkeypatch.setattr(
            rt,
            "explain_release_variant",
            lambda: (rt.RUNTIME_VARIANT_CPU, "测试宿主：无 NVIDIA 显卡"),
        )
        fetched = []
        manager = AiRuntimeManager(pip_runner=lambda *a: 0)
        status = manager.install_from_release(
            target,
            manifest_fetch=lambda v, proxy="": fetched.append(v) or {},
            progress=lambda p, m: None,
        )
        assert status.available
        assert fetched == []  # 已有环境：未拉清单未下载

    def test_broken_torch_rebuilds_from_release(self, tmp_path, monkeypatch):
        """半装环境（python 在、torch 坏）不走快路径，完整重建。

        回归场景：torch wheel 安装中断后重试——重下底座与 wheel
        重建 runtime，而不是误判「已安装」只补依赖。
        """
        import shutil

        import strange_uta_game.backend.application.ai_timing.runtime as rt

        target = tmp_path / "rt"
        (target / "runtime").mkdir(parents=True)
        (target / "runtime" / "python.exe").write_text(
            "#fake", encoding="utf-8"
        )
        manifest, url_map = self._fixture(tmp_path)
        torch_ok = {"ok": False}

        def _fake_build(exe):
            return ("2.7.1", "cpu") if torch_ok["ok"] else None

        monkeypatch.setattr(rt, "detect_torch_build", _fake_build)
        monkeypatch.setattr(
            rt,
            "_download_verified",
            lambda url, dest, **kw: shutil.copyfile(url_map[url], dest),
        )
        monkeypatch.setattr(
            rt,
            "explain_release_variant",
            lambda: (rt.RUNTIME_VARIANT_CPU, "测试宿主：无 NVIDIA 显卡"),
        )
        monkeypatch.setattr(rt, "detect_nvidia_gpu", lambda: "")
        monkeypatch.setattr(
            AiRuntimeManager,
            "probe",
            lambda self, python_exe="", timeout_s=30.0: RuntimeStatus(
                available=True, python_path=str(python_exe)
            ),
        )
        fetched = []

        def fake_runner(python, args, on_line, cancel):
            if any("torch-2.7.1+cpu.whl" in str(x) for x in args):
                torch_ok["ok"] = True
            on_line("Successfully installed\n")
            return 0

        manager = AiRuntimeManager(pip_runner=fake_runner)
        status = manager.install_from_release(
            target,
            manifest_fetch=lambda v, proxy="": fetched.append(v) or manifest,
            progress=lambda p, m: None,
        )
        assert status.available
        assert fetched == [rt.RUNTIME_VARIANT_CPU]
        assert (target / "runtime" / "python.exe").is_file()

    def test_cuda_release_preflight_disk(self, tmp_path, monkeypatch):
        """cu128 发行包路线的峰值磁盘预检：剩余不足直接报错不下载。"""
        import shutil as _shutil

        import strange_uta_game.backend.application.ai_timing.runtime as rt

        monkeypatch.setattr(
            rt,
            "explain_release_variant",
            lambda: (rt.RUNTIME_VARIANT_CUDA, "测试宿主：驱动达标"),
        )
        monkeypatch.setattr(rt, "detect_nvidia_gpu", lambda: "RTX Fake")

        class _DU:
            free = int(5.0 * 1024**3)

        monkeypatch.setattr(_shutil, "disk_usage", lambda p: _DU())
        manager = AiRuntimeManager(pip_runner=lambda *a: 0)
        fetched = []
        with pytest.raises(AiRuntimeError) as ei:
            manager.install_from_release(
                tmp_path / "rt",
                manifest_fetch=lambda v, proxy="": fetched.append(v) or {},
            )
        assert "峰值" in str(ei.value)
        assert fetched == []  # 预检在拉清单之前

    def test_frozen_install_delegates_to_release(self, tmp_path, monkeypatch):
        import sys as _sys

        monkeypatch.setattr(_sys, "frozen", True, raising=False)
        called = {}
        manager = AiRuntimeManager(pip_runner=lambda *a: 0)

        def _fake_release(target, **kwargs):
            called["target"] = Path(target)
            return RuntimeStatus(
                available=True,
                python_path=str(Path(target) / "runtime" / "python.exe"),
            )

        monkeypatch.setattr(manager, "install_from_release", _fake_release)
        status = manager.install(tmp_path / "rt")
        assert called["target"] == tmp_path / "rt"
        assert status.available


class TestFrozenInterpreterGuards:
    """打包版空解释器守卫：绝不把应用 exe 当 python 启动（幽灵进程）。"""

    def test_probe_frozen_empty_interpreter_never_spawns(self, monkeypatch):
        import sys as _sys

        import strange_uta_game.backend.application.ai_timing.runtime as rt

        spawned = []
        monkeypatch.setattr(
            rt.subprocess,
            "run",
            lambda *a, **k: spawned.append(a) or None,
        )
        monkeypatch.setattr(_sys, "frozen", True, raising=False)
        status = rt.AiRuntimeManager().probe("")
        assert spawned == []  # 没有任何子进程
        assert not status.available
        assert "安装 / 修复" in status.message

    def test_detect_torch_build_empty_interpreter_returns_none(self):
        import strange_uta_game.backend.application.ai_timing.runtime as rt

        assert rt.detect_torch_build("") is None

    def test_client_frozen_empty_interpreter_raises(self, monkeypatch):
        import sys as _sys

        from strange_uta_game.backend.application.ai_timing.worker.client import (
            AlignmentWorkerClient,
            AlignmentWorkerError,
        )

        monkeypatch.setattr(_sys, "frozen", True, raising=False)
        client = AlignmentWorkerClient()
        assert client._python_exe == ""
        with pytest.raises(AlignmentWorkerError, match="安装 / 修复"):
            client._ensure_started()

    def test_hidden_subprocess_kwargs_shape(self):
        from strange_uta_game.backend.infrastructure.windows import (
            hidden_subprocess_kwargs,
        )

        kw = hidden_subprocess_kwargs()
        if sys.platform == "win32":
            assert kw.get("creationflags")
            assert "startupinfo" in kw
        else:
            assert kw == {}


class TestRemoteSha256Verification:
    """G6：模型完整性以远端 LFS oid 为准——manifest 只存自算哈希会让
    损坏权重「自证」校验通过。"""

    def _transport_with_oids(self, files, oids):
        class _OidTransport(_FakeTransport):
            def list_files(self, repo_id, revision):
                return sorted(
                    (name, len(data), oids.get(name))
                    for name, data in files.items()
                )

        return _OidTransport(files=files)

    def test_matching_remote_sha_registers_manifest(self, tmp_path):
        import hashlib as _hl

        files = _hf_files()
        oids = {
            name: _hl.sha256(data).hexdigest() for name, data in files.items()
        }
        registry = ModelRegistry(tmp_path)
        transport = self._transport_with_oids(files, oids)
        service = ModelDownloadService(registry, transport)
        target = service.download("NextFire/demo", "wav2vec2")
        manifest = registry.read_manifest("NextFire/demo")
        by_name = {f.filename: f for f in manifest.files}
        assert by_name["model.safetensors"].sha256 == oids["model.safetensors"]
        assert registry.validate("NextFire/demo").state == "ok"
        assert target.is_dir()

    def test_sha_mismatch_rejects_and_keeps_unregistered(self, tmp_path):
        import hashlib as _hl

        files = _hf_files()
        oids = {
            name: _hl.sha256(data).hexdigest() for name, data in files.items()
        }
        # 远端 oid 与实际内容不符（被篡改/损坏的下载源）
        oids["model.safetensors"] = "f" * 64

        registry = ModelRegistry(tmp_path)
        transport = self._transport_with_oids(files, oids)
        service = ModelDownloadService(registry, transport)
        with pytest.raises(ModelRegistryError, match="完整性校验失败"):
            service.download("NextFire/demo", "wav2vec2")
        # manifest 不落盘 + 坏文件被删除，下次重下而不是复用
        assert not (registry.model_dir("NextFire/demo") / MANIFEST_NAME).exists()
        assert not (registry.model_dir("NextFire/demo") / "model.safetensors").exists()

    def test_reused_corrupt_file_with_known_oid_rejected(self, tmp_path):
        import hashlib as _hl

        files = _hf_files()
        oids = {
            name: _hl.sha256(data).hexdigest() for name, data in files.items()
        }
        registry = ModelRegistry(tmp_path)
        target = registry.model_dir("NextFire/demo")
        target.mkdir(parents=True)
        # 大小正确但内容损坏的「已下载」文件（与正确内容等长、内容不同）
        corrupt = b"X" * len(files["model.safetensors"])
        assert corrupt != files["model.safetensors"]
        (target / "model.safetensors").write_bytes(corrupt)
        transport = self._transport_with_oids(files, oids)
        service = ModelDownloadService(registry, transport)
        with pytest.raises(ModelRegistryError, match="完整性校验失败"):
            service.download("NextFire/demo", "wav2vec2")
        assert not (target / "model.safetensors").exists()

    def test_filter_model_files_passthrough_sha_entries(self):
        files = [
            ("model.safetensors", 13, "a" * 64),
            ("tf_model.h5", 9, "b" * 64),
            ("config.json", 26),
        ]
        filtered = filter_model_files(files)
        # 过滤保持原顺序与原形态（三元组原样透传，二元组不受影响）
        assert [item[0] for item in filtered] == [
            "model.safetensors",
            "config.json",
        ]
        assert ("model.safetensors", 13, "a" * 64) in filtered
