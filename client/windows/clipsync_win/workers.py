"""后台任务：所有网络/加解密都放到 QThread 里，避免卡住界面。"""

from __future__ import annotations

from typing import Any, Callable

from PyQt6.QtCore import QThread, QTimer, pyqtSignal


class Worker(QThread):
    done = pyqtSignal(object)
    failed = pyqtSignal(str)

    def __init__(self, fn: Callable[..., Any], *args, **kwargs):
        super().__init__()
        self._fn = fn
        self._args = args
        self._kwargs = kwargs

    def run(self):
        try:
            self.done.emit(self._fn(*self._args, **self._kwargs))
        except Exception as e:  # noqa: BLE001
            self.failed.emit(f"{type(e).__name__}: {e}")


class WorkerPool:
    """持有 QThread 引用，防止被 GC 掉。"""

    def __init__(self):
        self._live = []
        self._closing = False
        self._on_drained = None

    def submit(self, fn, *args, on_done=None, on_error=None, finish_on_shutdown=False, **kwargs):
        if self._closing:
            raise RuntimeError("程序正在退出，无法启动后台任务")
        w = Worker(fn, *args, **kwargs)

        def deliver(callback, value):
            if callback and (not self._closing or finish_on_shutdown):
                callback(value)

        w.done.connect(lambda value: deliver(on_done, value))
        w.failed.connect(lambda error: deliver(on_error, error))
        w.finished.connect(lambda: self._discard(w))
        self._live.append(w)
        try:
            w.start()
        except Exception:
            self._live.remove(w)
            raise
        return w

    def shutdown(self, on_drained):
        """拒绝新任务，等待已启动任务结束，不强制终止网络操作。"""
        if self._closing:
            return
        self._closing = True
        self._on_drained = on_drained
        self._finish_shutdown_if_drained()

    def _finish_shutdown_if_drained(self):
        if self._closing and not self._live and self._on_drained is not None:
            callback, self._on_drained = self._on_drained, None
            # 让已完成的模态登录/注册回调先退出嵌套事件循环并保存结果。
            QTimer.singleShot(0, callback)

    def _discard(self, w):
        try:
            self._live.remove(w)
        except ValueError:
            pass
        self._finish_shutdown_if_drained()
