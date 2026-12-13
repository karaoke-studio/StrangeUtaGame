"""Audio module.

本包以 ``bass_available`` 暴露「BASS 运行库是否可用」这一能力信号：
Windows（bass.dll）与放置了对应平台运行库的 mac/linux（libbass.dylib/.so，
目录映射见 bass_engine.py）；运行库缺失/加载失败时回落到
``SoundDeviceEngine``（已内置 TSM 变速），可用平台行为不变。
"""

from __future__ import annotations

import os
import sys

from .base import (
    IAudioEngine,
    AudioError,
    AudioLoadError,
    AudioPlaybackError,
    PlaybackState,
    AudioInfo,
)

def _sounddevice_engine():
    # Importing sounddevice enumerates audio devices in PortAudio. A lyrics
    # parser or a BASS player shouldn't pay for that, or require PortAudio.
    try:
        from .sounddevice_engine import SoundDeviceEngine
    except ImportError:  # AI runtime without playback dependencies
        return None
    return SoundDeviceEngine


def __getattr__(name: str):
    if name == "SoundDeviceEngine":
        return _sounddevice_engine()
    raise AttributeError(name)


# BASS 能力信号：运行库加载成功才为 True（Windows: bass.dll；mac/linux:
# libbass.dylib/.so，目录映射见 bass_engine.py）。失败时静默回落，绝不让
# 应用启动失败。posix 上 bass_engine 对运行库缺失采用软失败（_bass=None，
# 模块仍可导入），故除捕获导入异常外还需按 _bass is None 判定；win32 缺
# DLL 时 ctypes.CDLL 抛 OSError。两者都要覆盖。
bass_available = False
try:
    from .bass_engine import BassEngine, _bass as _bass_lib
    from .bass_tsm_engine import BassTsmEngine

    if _bass_lib is not None:
        bass_available = True
    else:
        BassEngine = None  # type: ignore[assignment,misc]
        BassTsmEngine = None  # type: ignore[assignment,misc]
except (ImportError, OSError, AttributeError):
    BassEngine = None  # type: ignore[assignment,misc]
    BassTsmEngine = None  # type: ignore[assignment,misc]


def prepare_embedded_bass(hq_enabled: bool):
    """Open the Windows output device off the GUI thread, then adopt it there.

    Only native BASS objects cross this boundary. PortAudio and the Qt device
    monitor keep their existing startup path. Closing the generator while the
    driver is opening must still release the resulting engine.
    """
    if (sys.platform != "win32" or not bass_available or os.environ.get("SUG_FORCE_SD_AUDIO")
            or not hasattr(_bass_lib, "BASS_GetDevice") or not hasattr(_bass_lib, "BASS_SetDevice")):
        return None

    from concurrent.futures import ThreadPoolExecutor

    def create():
        engine = BassTsmEngine() if hq_enabled else BassEngine()
        device = _bass_lib.BASS_GetDevice() if engine._initialized else None
        return engine, device

    def discard(work):
        if not work.cancelled() and work.exception() is None:
            engine, device = work.result()
            if device is not None:
                _bass_lib.BASS_SetDevice(device)
            engine.release()

    pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="SUG-Audio")
    work = pool.submit(create)
    adopted = False
    try:
        yield work
        engine, device = work.result()
        # BASS keeps the current output device per thread. Use the resolved
        # index, not the -1 default selector, including on a silent device.
        if device is not None and not _bass_lib.BASS_SetDevice(device):
            return None
        adopted = True
        return engine
    finally:
        if not adopted:
            work.add_done_callback(discard)
        pool.shutdown(wait=False, cancel_futures=True)


def select_audio_engine(hq_enabled: bool) -> IAudioEngine:
    """按 BASS 可用性选择音频引擎实例。

    - BASS 不可用（mac 等）：返回 ``SoundDeviceEngine``（其内置 TSMRenderCache
      承担 HQ 变速，HQ 开关在此平台为 no-op）。
    - BASS 可用（Windows）：HQ 开 → ``BassTsmEngine``（离线预渲染）；关 → ``BassEngine``。

    调试开关 ``SUG_FORCE_SD_AUDIO=1``：强制使用回退引擎。用于在 Windows 上
    实测回退引擎的行为（如 #126 默认输出设备切换跟随）——BASS 平台平时
    走不到该引擎，只能这样打开。正常发布路径不受影响。
    """
    use_bass = bass_available and BassEngine is not None and BassTsmEngine is not None
    if os.environ.get("SUG_FORCE_SD_AUDIO") or not use_bass:
        engine = _sounddevice_engine()
        if engine is not None:
            return engine()
        if not use_bass:
            raise ImportError("No available playback engine")
    return BassTsmEngine() if hq_enabled else BassEngine()


__all__ = [
    "IAudioEngine",
    "AudioError",
    "AudioLoadError",
    "AudioPlaybackError",
    "PlaybackState",
    "AudioInfo",
    "SoundDeviceEngine",
    "bass_available",
    "select_audio_engine",
]
if bass_available:
    __all__ += ["BassEngine", "BassTsmEngine"]
