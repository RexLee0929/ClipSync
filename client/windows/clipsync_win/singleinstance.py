"""单实例保护 + 安装期互斥。

两层：
  1. **命名互斥量**（`Local\\ClipSync.AppMutex`）：这是 Inno Setup 的 AppMutex 认的东西，
     安装/卸载时安装程序靠它检测「程序正在运行」并安全地请求关闭。
  2. **QLocalServer**：第二实例把「显示窗口」消息发给第一个实例后自行退出，
     实现「再次启动 = 唤起已有窗口」的体验。

互斥量必须始终被持有（在进程生命周期内），否则安装程序会误判为未运行。
"""

from __future__ import annotations

import os
import sys
import time

from PyQt6.QtCore import QObject, pyqtSignal
from PyQt6.QtNetwork import QLocalServer, QLocalSocket

from clipsync_win import paths
from clipsync_win.version import APP_MUTEX, APP_ID

_IS_WIN = sys.platform.startswith("win")


class _NamedMutex:
    """Windows 命名互斥量；非 Windows 退化为进程内标志（不影响单实例体验）。"""

    def __init__(self, name: str):
        self.name = name
        self._handle = None

    @staticmethod
    def _kernel32():
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateMutexW.argtypes = (ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR)
        kernel32.CreateMutexW.restype = wintypes.HANDLE
        kernel32.ReleaseMutex.argtypes = (wintypes.HANDLE,)
        kernel32.ReleaseMutex.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
        kernel32.CloseHandle.restype = wintypes.BOOL
        return kernel32

    def acquire(self) -> bool:
        """返回 True 表示本次是「第一个」持有者；系统调用失败时抛出异常。"""
        if not _IS_WIN:
            return True
        import ctypes

        kernel32 = self._kernel32()
        ctypes.set_last_error(0)
        handle = kernel32.CreateMutexW(None, True, f"Local\\{self.name}")
        error = ctypes.get_last_error()
        if not handle:
            raise ctypes.WinError(error)
        if error == 183:  # ERROR_ALREADY_EXISTS：没有取得所有权，只关闭新句柄
            if not kernel32.CloseHandle(handle):
                raise ctypes.WinError(ctypes.get_last_error())
            return False
        self._handle = handle
        return True

    def release(self):
        if self._handle and _IS_WIN:
            import ctypes

            kernel32 = self._kernel32()
            handle = self._handle
            released = kernel32.ReleaseMutex(handle)
            release_error = ctypes.get_last_error() if not released else 0
            closed = kernel32.CloseHandle(handle)
            close_error = ctypes.get_last_error() if not closed else 0
            if closed:
                self._handle = None
            if not released or not closed:
                raise ctypes.WinError(release_error or close_error)


def wait_for_restart_parent(pid: int, timeout_ms: int = 30000):
    """重启子进程有限等待旧进程退出，避免提前释放单实例保护。"""
    if not _IS_WIN:
        raise RuntimeError("当前平台不支持重启进程交接")
    import ctypes
    from ctypes import wintypes

    kernel32 = _NamedMutex._kernel32()
    kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    kernel32.WaitForSingleObject.restype = wintypes.DWORD
    handle = kernel32.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
    if not handle:
        error = ctypes.get_last_error()
        if error == 87:  # 旧进程已退出
            return
        raise ctypes.WinError(error)
    try:
        result = kernel32.WaitForSingleObject(handle, timeout_ms)
        if result == 0:
            return
        if result == 0x102:
            raise RuntimeError("等待旧进程退出超时，请检查原程序是否仍在运行。")
        raise ctypes.WinError(ctypes.get_last_error())
    finally:
        kernel32.CloseHandle(handle)


class SingleInstanceGuard(QObject):
    activated = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        # 测试/多实例场景用 CLIPSYNC_INSTANCE_TAG 隔离互斥量与本地套接字，
        # 免得自动化测试被「用户正开着的那份」挡下来。
        tag = "Dev" if getattr(sys, "_clipsync_dev", False) else (os.environ.get("CLIPSYNC_INSTANCE_TAG") or "").strip()
        self.tag = tag
        # Local 命名空间按 Windows 会话隔离；管道名称也使用相同的会话身份。
        session = 0
        if _IS_WIN:
            import ctypes
            from ctypes import wintypes
            kernel32 = _NamedMutex._kernel32()
            kernel32.GetCurrentProcessId.restype = wintypes.DWORD
            kernel32.ProcessIdToSessionId.argtypes = (wintypes.DWORD, ctypes.POINTER(wintypes.DWORD))
            kernel32.ProcessIdToSessionId.restype = wintypes.BOOL
            session_id = wintypes.DWORD()
            if not kernel32.ProcessIdToSessionId(kernel32.GetCurrentProcessId(), ctypes.byref(session_id)):
                raise ctypes.WinError(ctypes.get_last_error())
            session = session_id.value
        suffix = f".{tag}" if tag else ""
        self.key = f"{APP_ID}.SingleInstance.Session{session}{suffix}"
        self.mutex = _NamedMutex(f"{APP_MUTEX}.SingleInstance{suffix}")
        self._installer_handle = None
        self._activation_ready = False
        self._activation_pending = False
        self._server = QLocalServer(self)
        self._server.newConnection.connect(self._on_new_connection)

    def try_run(self, activate=True) -> bool:
        """返回 True 表示本进程应当继续运行。

        注意：即使检测到已有实例（互斥量已被占用），也要先释放自己这次的句柄，
        再让调用方退出——否则会把「已存在」误当成「我持有」。
        """
        held = self.mutex.acquire()
        if not held:
            if not activate:
                return False
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                sock = QLocalSocket()
                sock.connectToServer(self.key)
                if sock.waitForConnected(120):
                    if sock.write(b"show") == 4:
                        sock.flush()
                        if sock.bytesToWrite() == 0 or sock.waitForBytesWritten(300):
                            if sock.bytesAvailable() or sock.waitForReadyRead(300):
                                if bytes(sock.readAll()) == b"ok":
                                    sock.disconnectFromServer()
                                    return False
                    sock.abort()
                time.sleep(min(0.12, max(0, deadline - time.monotonic())))
            raise RuntimeError("已有实例未响应唤醒请求，请检查是否正在退出或无响应。")

        try:
            self.check_legacy()
        except Exception:
            self.mutex.release()
            raise

        QLocalServer.removeServer(self.key)
        if not self._server.listen(self.key):
            self.release()
            raise RuntimeError(f"无法建立单实例监听：{self._server.errorString()}")
        return True

    def check_legacy(self):
        if _IS_WIN and not self.tag:
            import ctypes
            kernel32 = self.mutex._kernel32()
            ctypes.set_last_error(0)
            self._installer_handle = kernel32.CreateMutexW(None, False, f"Local\\{APP_MUTEX}")
            error = ctypes.get_last_error()
            if not self._installer_handle:
                raise ctypes.WinError(error)
            if error == 183:
                kernel32.CloseHandle(self._installer_handle)
                self._installer_handle = None
                raise RuntimeError("检测到旧版客户端正在运行，请先退出所有旧版客户端。")

    def release(self):
        try:
            self._server.close()
        except Exception:
            pass
        self.mutex.release()
        if self._installer_handle:
            self.mutex._kernel32().CloseHandle(self._installer_handle)
            self._installer_handle = None

    def shutdown(self):
        """正常退出时关闭本地套接字，保留互斥量直到进程终止。

        避免退出过程中提前允许新的实例启动；重启子进程等待旧进程退出。
        """
        try:
            self._server.close()
        except Exception:
            pass
        # 注意：这里刻意不调用 self.mutex.release()。

    def set_activation_handler(self, handler):
        self.activated.connect(handler)
        self._activation_ready = True
        if self._activation_pending:
            self._activation_pending = False
            self.activated.emit()

    def _on_new_connection(self):
        while self._server.hasPendingConnections():
            conn = self._server.nextPendingConnection()
            if conn is None:
                continue
            conn.readyRead.connect(lambda c=conn: self._consume(c))
            if conn.bytesAvailable():
                self._consume(conn)

    def _consume(self, conn):
        try:
            data = bytes(conn.readAll())
            if b"show" in data:
                if self._activation_ready:
                    self.activated.emit()
                else:
                    self._activation_pending = True
                conn.write(b"ok")
                conn.flush()
                conn.waitForBytesWritten(300)
        except Exception:
            pass
        finally:
            try:
                conn.close()
                conn.deleteLater()
            except Exception:
                pass