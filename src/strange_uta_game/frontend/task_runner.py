"""自回收后台任务运行器 — 线程生命周期与 UI owner 解耦。

解决问题：QThread 以 UI 控件为 parent 时，控件销毁会连带析构仍在运行的
线程，触发 ``QThread: Destroyed while thread is still running`` 或原生
fast-fail 崩溃（实测 -1073740791）。

设计（纯信号驱动，正常 UI 路径无 ``wait()``）：

- 线程不 parent 到任何 UI 控件，由本模块的进程级注册表持 Python 强引用，
  ``thread.finished`` 后注销并 ``deleteLater``——控件销毁与否都不影响回收。
- ``worker.finished/error → thread.quit``：worker 一返回（含取消路径）事件
  循环即退出；``thread.finished → thread.deleteLater`` 保证线程停止后才销毁。
- ``worker.finished/error → worker.deleteLater`` 是 worker 线程内的直连
  延迟删除，可能在主线程消费排队信号**之前**就把 worker 析构掉——因此 UI
  槽绝不使用 ``sender()``（会拿到悬垂指针）。身份过滤改由 :class:`TaskRelay`
  完成：每个任务一个中继 QObject，parent 为 UI owner（owner 销毁 → 中继
  销毁 → 排队信号被 Qt 丢弃）；中继槽先以 ``is_current()`` 闭包判定任务
  是否仍为当前任务，过期结果直接丢弃。
- ``owner.destroyed → worker.request_cancel``：支持取消的任务会收到取消请求；
  不可中断的文件解析自行结束，结果不再发往已销毁的 UI。
- 应用退出（``aboutToQuit``）：专门的收尾流程允许 ``wait``——取消全部任务并
  等待线程结束，避免解释器关闭时的原生崩溃。
"""

from __future__ import annotations

import atexit
from typing import Callable

from PyQt6 import sip
from PyQt6.QtCore import QCoreApplication, QObject, QThread

# (thread, worker) 强引用；thread.finished 后自动注销。
_TASKS: list[tuple[QThread, QObject]] = []
_shutdown_hooked = False


class TaskRelay(QObject):
    """worker 信号 → UI 槽 的主线程中继，自带任务身份过滤。

    parent 必须是 UI owner：owner 销毁时本对象随之销毁，worker 发往本对象
    的排队信号被 Qt 丢弃，不会触碰已销毁的 UI。每个任务一个实例；
    ``is_current`` 是捕获了 worker 与 owner 状态的闭包（仅在 owner 存活
    时才会被调用——中继是 owner 的子对象）。
    """

    def __init__(
        self,
        owner: QObject,
        is_current: Callable[[], bool],
        on_progress: Callable | None = None,
        on_finished: Callable | None = None,
        on_error: Callable | None = None,
        on_done: Callable | None = None,
    ):
        super().__init__(owner)
        self._is_current = is_current
        self._on_progress = on_progress
        self._on_finished = on_finished
        self._on_error = on_error
        self._on_done = on_done
        self.worker_thread: QThread | None = None
        self.cancel_worker: Callable | None = None

    def _cancel(self) -> None:
        if self.cancel_worker is not None:
            self.cancel_worker()

    def _progress(self, *args) -> None:
        if self._is_current() and self._on_progress is not None:
            self._on_progress(*args)

    def _deliver(self, callback, *args) -> None:
        # 宿主可以在完成信号的槽中同步销毁整个界面（包括这个中继）。
        # 从嵌套事件循环返回时，不能再对已销毁的 QObject 调用 deleteLater。
        current = self._is_current()
        try:
            if current and callback is not None:
                callback(*args)
        finally:
            if not sip.isdeleted(self):
                # 避免长期存活的窗口持有所有已完成的 worker 和解析数据。
                self.deleteLater()
                if current and self._on_done is not None:
                    self._on_done()

    def _finished(self, *args) -> None:
        self._deliver(self._on_finished, *args)

    def _error(self, message) -> None:
        self._deliver(self._on_error, message)


def _hook_app_shutdown() -> None:
    global _shutdown_hooked
    if _shutdown_hooked:
        return
    app = QCoreApplication.instance()
    if app is None:
        return
    _shutdown_hooked = True
    app.aboutToQuit.connect(shutdown)
    # 只调用 processEvents() 的脚本没有 app.exec()，进程退出时不会发出
    # aboutToQuit。此时也要等已受理的写盘结束。正常退出后注册表已为空。
    atexit.register(shutdown)


def _unregister(thread: QThread) -> None:
    for i, (t, _w) in enumerate(_TASKS):
        if t is thread:
            del _TASKS[i]
            return


def start_task(
    owner: QObject,
    worker: QObject,
    *,
    on_progress: Callable | None = None,
    on_finished: Callable | None = None,
    on_error: Callable | None = None,
    on_done: Callable | None = None,
    is_current: Callable[[object], bool] | None = None,
) -> TaskRelay:
    """启动自回收后台任务并经中继连接 UI 槽。

    中继以 owner 为 parent，owner 销毁时 UI 回调自动断开。进度和完成
    信号透传全部参数。当前任务成功或失败后调用 on_done 清理请求状态，
    过期任务由 is_current(worker) 过滤，不进入回调。
    """
    _hook_app_shutdown()
    thread = QThread()  # 不 parent 到 owner：控件销毁不得析构运行中的线程
    worker.moveToThread(thread)
    thread.started.connect(worker.run)

    def current() -> bool:
        return is_current is None or is_current(worker)

    relay = TaskRelay(
        owner,
        current,
        on_progress,
        on_finished,
        on_error,
        on_done,
    )
    relay.worker_thread = thread
    if on_progress is not None:
        worker.progress.connect(relay._progress)
    worker.finished.connect(relay._finished)
    worker.error.connect(relay._error)

    # 自回收链（不依赖任何 UI 对象存活）：
    # worker 返回（含取消）→ 退线程事件循环 → 线程停止后销毁两者。
    worker.finished.connect(thread.quit)
    worker.error.connect(thread.quit)
    worker.finished.connect(worker.deleteLater)
    worker.error.connect(worker.deleteLater)
    thread.finished.connect(thread.deleteLater)
    thread.finished.connect(lambda t=thread: _unregister(t))
    # 随中继释放取消槽，避免 owner 持有所有历史任务。
    relay.cancel_worker = getattr(worker, "request_cancel", None)
    if relay.cancel_worker is not None:
        owner.destroyed.connect(relay._cancel)

    _TASKS.append((thread, worker))
    thread.start()
    return relay


def running_tasks() -> int:
    return len(_TASKS)


def shutdown(timeout_ms: int = 3000) -> None:
    """应用退出收尾：取消全部任务并等待线程结束（仅退出路径允许 wait）。"""
    for _thread, worker in list(_TASKS):
        if not sip.isdeleted(worker) and (cancel := getattr(worker, "request_cancel", None)):
            cancel()
    for thread, _worker in list(_TASKS):
        if sip.isdeleted(thread):
            _unregister(thread)
            continue
        thread.quit()
        if thread.wait(timeout_ms):
            _unregister(thread)
