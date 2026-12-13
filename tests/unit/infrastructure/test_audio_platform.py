"""跨平台音频入口契约测试：BASS 可用性守卫与引擎选择。"""

import pytest

from strange_uta_game.backend.infrastructure import audio
from strange_uta_game.backend.infrastructure.audio import (
    IAudioEngine,
    bass_available,
    select_audio_engine,
)
from strange_uta_game.backend.infrastructure.audio.sounddevice_engine import (
    SoundDeviceEngine,
)


def test_audio_package_exposes_availability_signal():
    """包必须暴露 bass_available 布尔信号与 SoundDeviceEngine（跨平台默认引擎）。"""
    assert isinstance(bass_available, bool)
    assert audio.SoundDeviceEngine is SoundDeviceEngine


def test_select_audio_engine_falls_back_when_bass_unavailable(monkeypatch):
    """BASS 不可用时，无论 HQ 开关都返回 SoundDeviceEngine。"""
    monkeypatch.setattr(audio, "bass_available", False)
    for hq in (True, False):
        engine = select_audio_engine(hq_enabled=hq)
        assert isinstance(engine, SoundDeviceEngine)
        assert isinstance(engine, IAudioEngine)


@pytest.mark.skipif(
    not bass_available,
    reason="仅在 BASS 可用（Windows）平台验证 BASS 引擎选型",
)
def test_select_audio_engine_uses_bass_when_available(monkeypatch):
    """BASS 可用时按 HQ 开关在 BassTsmEngine / BassEngine 间选择。"""
    from strange_uta_game.backend.infrastructure.audio import BassEngine, BassTsmEngine

    monkeypatch.delenv("SUG_FORCE_SD_AUDIO", raising=False)
    monkeypatch.setattr(audio, "bass_available", True)
    monkeypatch.setattr(
        audio, "_sounddevice_engine", lambda: pytest.fail("unexpected PortAudio initialization"),
    )
    assert isinstance(select_audio_engine(hq_enabled=True), BassTsmEngine)
    assert isinstance(select_audio_engine(hq_enabled=False), BassEngine)


def test_force_sd_audio_still_selects_sounddevice(monkeypatch):
    monkeypatch.setenv("SUG_FORCE_SD_AUDIO", "1")
    assert isinstance(select_audio_engine(hq_enabled=True), SoundDeviceEngine)


def test_create_keysound_player_falls_back_when_bass_unavailable(monkeypatch):
    """BASS 不可用时工厂返回 SoundDeviceKeySoundPlayer。"""
    from strange_uta_game.backend.infrastructure.audio import keysound_player
    from strange_uta_game.backend.infrastructure.audio.keysound_player import (
        SoundDeviceKeySoundPlayer,
        create_keysound_player,
    )

    monkeypatch.setattr(keysound_player, "bass_available", False)
    player = create_keysound_player()
    assert isinstance(player, SoundDeviceKeySoundPlayer)


@pytest.mark.parametrize("high_quality", [False, True])
def test_embedded_bass_adopts_worker_device_or_releases_on_close(monkeypatch, high_quality):
    import threading
    from types import SimpleNamespace

    main_thread = threading.get_ident()
    started = threading.Event()
    resume = threading.Event()
    released = threading.Event()
    bindings = []

    class Engine:
        _initialized = True

        def __init__(self):
            self.thread = threading.get_ident()
            started.set()
            assert resume.wait(5)

        def release(self):
            released.set()

    lib = SimpleNamespace(
        BASS_GetDevice=lambda: 0,
        BASS_SetDevice=lambda device: bindings.append((device, threading.get_ident())) or True,
    )
    monkeypatch.setattr(audio.sys, "platform", "win32")
    monkeypatch.delenv("SUG_FORCE_SD_AUDIO", raising=False)
    monkeypatch.setattr(audio, "bass_available", True)
    monkeypatch.setattr(audio, "_bass_lib", lib, raising=False)
    monkeypatch.setattr(audio, "BassTsmEngine" if high_quality else "BassEngine", Engine)
    steps = audio.prepare_embedded_bass(high_quality)
    future = next(steps)
    assert started.wait(5) and not future.done()
    steps.close()
    resume.set()
    assert released.wait(5)

    bindings.clear()
    released.clear()
    steps = audio.prepare_embedded_bass(high_quality)
    next(steps).result(timeout=5)
    with pytest.raises(StopIteration) as done:
        next(steps)
    assert done.value.value.thread != main_thread
    assert bindings == [(0, main_thread)]
    assert not released.is_set()

    monkeypatch.setenv("SUG_FORCE_SD_AUDIO", "1")
    assert list(audio.prepare_embedded_bass(high_quality)) == []
