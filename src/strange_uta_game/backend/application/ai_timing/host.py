"""AI 打轴宿主协议（阶段 G，embedded 注入点）。

SUG standalone 运行时没有宿主（``None``），AI 打轴使用自身默认配置；
embedded 模式下由工作台在 ``for_embedding(..., ai_timing_host=...)``
注入一个满足本协议的对象，提供：

- 工作台当前分离环境状态（§6.2：跟随工作台设置，不装第二份 Runtime）；
- 会话人声查找（本次会话已分离、与原音频匹配的人声 → 零分离复用）；
- 人声分离执行（缺人声时调用一次工作台现有分离任务）；
- AI 缓存根目录（宿主注入的 ``.cache`` 范围，§7.2）。

协议方法使用纯 Python 类型（dict/Path/callable），宿主实现不依赖
SUG 的任何导入——跨仓库契约只靠鸭子类型 + 本文档。
"""

from pathlib import Path
from typing import Callable, Optional, Protocol, runtime_checkable

ProgressFn = Callable[[str, int, str], None]
CancelFn = Callable[[], bool]


@runtime_checkable
class AiTimingHost(Protocol):
    """工作台向 SUG AI 打轴注入的能力集合（§9 契约）。"""

    def separation_status(self) -> dict:
        """当前分离环境状态。

        返回 ``{"available": bool, "model": str, "message": str}``；
        message 为中文（不可用时给出可操作原因）。

        可选字段 ``"busy": True``：环境已配置且健康，但此刻有分离任务
        排队/执行中（available=False）。SUG 据此**不回落**内置分离而是
        提示用户稍后重试——静默换一套 runtime/模型（CPU 上数分钟）会被
        用户当成卡死。未实现该字段的旧宿主行为不变（照旧回落）。
        """
        ...

    def effective_identity(self) -> dict:
        """当前生效的人声分离身份（人声缓存键组成，§6.4）。

        返回 ``{"model": str, "stem": str, "params": dict}``；
        embedded 始终跟随工作台当前「分离人声」设置。
        """
        ...

    def find_session_vocal(
        self, source_path: Path, media_sha256: str
    ) -> Optional[Path]:
        """查找本次会话已分离、可与 source_path 匹配的人声文件。

        匹配以工作台会话产物记录为准（严格命名 + 会话内产出），
        找不到返回 None。
        """
        ...

    def separate_vocal(
        self,
        source_path: Path,
        on_progress: ProgressFn,
        is_cancelled: CancelFn,
    ) -> Path:
        """执行一次人声分离（阻塞；完成后返回人声文件路径）。

        取消：``is_cancelled`` 返回 True 时应尽快停止，可抛出标准库的
        ``concurrent.futures.CancelledError``。其他异常作为失败原因展示。
        """
        ...

    def ai_cache_dir(self) -> Path:
        """SUG AI 缓存根目录（宿主 ``.cache`` 范围内）。"""
        ...

    def runtime_python(self) -> Optional[str]:
        """（可选，方案 B）宿主托管 Runtime 的 python.exe 路径。

        SUG 检测到该方法且路径存在时，「安装/修复」改为向该解释器
        **增量**安装 AI 依赖（不建 venv、不重装 torch，torchaudio 按
        其 torch 版本自动配对）；宿主 torch 比最新的 torchaudio 还新时
        精确钉子无候选——torchaudio 2.11 起与 torch 解耦，SUG 只补最新
        torchaudio、保留宿主 torch；仅回退到 2.11 以前才需要连 torch
        一起对齐（装完经 ``note_runtime_changed`` 重登记）。返回 None /
        路径不存在时：嵌入模式引导去宿主分离页安装，或经确认后独立
        安装兜底。能力发现用 ``getattr``，不实现也不影响协议。
        """
        ...

    def note_runtime_changed(self) -> bool:
        """（可选，方案 B 配套）托管 Runtime 被受信增量修改的通知。

        SUG 的增量安装会升级/降级宿主清单登记在案的共用包，装完后
        调用本方法让宿主按磁盘现状重登记清单——否则宿主下次启动的
        完整性校验会报「文件缺失或损坏」。返回 False / 未实现时 SUG
        静默跳过；standalone 无宿主，天然不触发。
        """
        ...

    def stop_separation_service(self, timeout_s: float = 30) -> dict:
        """（可选，方案 B 配套）增量安装前停止宿主分离服务。

        宿主分离服务进程已加载的 torch 等 ``.pyd`` 会锁住 runtime 的
        site-packages——SUG 的 ``install_shared`` 直接开 pip 覆盖被锁
        文件可能半失败、留下新旧混杂的安装。SUG 在开 pip **前**调用
        本方法：宿主应阻塞等到服务真正停止（穿过异步停止的中间态）
        才返回，之后 pip 才开始写入。有分离任务在执行时拒绝
        （``stopped=False`` + 中文原因，不打断任务）；服务本就没跑时
        幂等返回 ``stopped=True``。装完由 ``note_runtime_changed``
        重登记并重启服务；装前没跑则无需显式恢复——``separate_vocal``
        执行时会自动拉起。返回 ``{"stopped": bool, "message": str}``；
        未实现时 SUG 静默跳过（``getattr`` 能力发现）。
        """
        ...

    def open_separation_page(self) -> bool:
        """（可选）跳转到宿主的分离环境页（如工作台第 2 步）。

        嵌入模式下宿主 Runtime 未安装时，SUG 弹窗展示「去安装」入口，
        点击后调用本方法完成页面跳转；返回 False / 未实现时 SUG 回落
        为文字提示。
        """
        ...


def is_ai_timing_host(obj: object) -> bool:
    """运行时判定对象是否满足宿主协议（全部方法存在即可）。"""
    if obj is None:
        return False
    required = (
        "separation_status",
        "effective_identity",
        "find_session_vocal",
        "separate_vocal",
        "ai_cache_dir",
    )
    return all(hasattr(obj, name) for name in required)


__all__ = ["AiTimingHost", "is_ai_timing_host", "ProgressFn", "CancelFn"]
