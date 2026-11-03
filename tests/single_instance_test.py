#!/usr/bin/env python3
"""单实例保护与退出时的互斥量生命周期。

    .venv/Scripts/python.exe tests/single_instance_test.py

验证正常退出时持有互斥量、重复打开被拒绝、释放后可以重新启动。
同时用互相独立的进程验证命名互斥量的实际生命周期。
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "client"))
sys.path.insert(0, os.path.join(ROOT, "client", "windows"))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
# 用独立 tag，避免撞上用户正在运行的实例
_TAG = "singleinstance-test-" + uuid.uuid4().hex
os.environ["CLIPSYNC_INSTANCE_TAG"] = _TAG
_SANDBOX = tempfile.TemporaryDirectory(prefix="clipsync-singleinstance-test-")
os.environ["CLIPSYNC_DATA_DIR"] = _SANDBOX.name
os.environ["CLIPSYNC_CONFIG_DIR"] = str(Path(_SANDBOX.name) / "config")
os.environ["CLIPSYNC_REGISTRY_SANDBOX"] = str(Path(_SANDBOX.name) / "registry.json")

from PyQt6.QtWidgets import QApplication  # noqa: E402

from clipsync_win.singleinstance import SingleInstanceGuard  # noqa: E402

PASS, FAIL = [], []


def check(cond, msg):
    (PASS if cond else FAIL).append(msg)
    print(("  [OK]   " if cond else "  [FAIL] ") + msg)


def test_wait_for_restart_parent_process():
    if not sys.platform.startswith("win"):
        return

    import threading
    from unittest.mock import patch
    from clipsync_win import singleinstance as instance_mod

    with tempfile.TemporaryDirectory(prefix="clipsync-restart-") as sandbox:
        isolated = {
            "CLIPSYNC_INSTANCE_TAG": "restart-" + uuid.uuid4().hex,
            "CLIPSYNC_DATA_DIR": sandbox,
            "CLIPSYNC_CONFIG_DIR": str(Path(sandbox) / "config"),
            "CLIPSYNC_REGISTRY_SANDBOX": str(Path(sandbox) / "registry.json"),
        }
        env = {key: value for key, value in os.environ.items()
               if not key.startswith("CLIPSYNC_")}
        env.update(isolated)
        child = subprocess.Popen(
            [sys.executable, "-c", "import sys; print('ready', flush=True); sys.stdin.read(1)"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            env=env, cwd=sandbox,
        )
        try:
            ready = threading.Event()
            output = []

            def read_ready():
                output.append(child.stdout.readline())
                ready.set()

            threading.Thread(target=read_ready, daemon=True).start()
            assert ready.wait(5) and output and output[0].strip() == b"ready" and child.poll() is None

            real_kernel = instance_mod._NamedMutex._kernel32()
            closed = []

            class KernelProxy:
                def __getattr__(self, name):
                    return getattr(real_kernel, name)

                def CloseHandle(self, handle):
                    result = real_kernel.CloseHandle(handle)
                    closed.append((handle, result))
                    return result

            with patch.dict(os.environ, isolated), \
                 patch.object(instance_mod._NamedMutex, "_kernel32", return_value=KernelProxy()):
                try:
                    instance_mod.wait_for_restart_parent(child.pid, timeout_ms=100)
                except RuntimeError as exc:
                    assert "超时" in str(exc)
                else:
                    raise AssertionError("活动进程应当等待超时")
                assert len(closed) == 1 and closed[-1][1], "超时后应关闭进程句柄"
                child.stdin.write(b"x")
                child.stdin.flush()
                child.wait(timeout=5)
                assert child.returncode == 0
                instance_mod.wait_for_restart_parent(child.pid, timeout_ms=1000)
                assert len(closed) == 2 and closed[-1][1], "成功后应关闭进程句柄"
        finally:
            if child.poll() is None:
                child.terminate()
            child.wait(timeout=5)
            child.stdin.close()
            child.stdout.close()


def main() -> int:
    if sys.platform.startswith("win"):
        test_wait_for_restart_parent_process()
        check(True, "真实子进程的重启等待超时、退出及句柄释放")
    app = QApplication.instance() or QApplication(sys.argv)

    print("▶ 首个实例：应当拿到所有权")
    first = SingleInstanceGuard()
    check(first.try_run() is True, "第一个实例 try_run 返回 True")

    print("▶ 第二个实例：应被拒绝（单实例生效）")
    second = SingleInstanceGuard()
    check(not second.mutex.acquire(), "第二个实例被互斥量拒绝")

    print("▶ 退出路径 shutdown()：只关套接字，互斥量仍被本进程持有")
    first.shutdown()
    third = SingleInstanceGuard()
    # 关键回归点：旧代码在 quit() 里 release() 掉互斥量，这里会变成 True（=可多开）
    check(not third.mutex.acquire(),
          "shutdown 后新实例仍被拒绝（互斥量保留到进程结束）")

    print("▶ 显式释放互斥量：释放后新实例可以取得所有权")
    # 用独立 tag，避免前面几个 guard 的句柄还开着、命名对象不销毁而串扰本用例
    os.environ["CLIPSYNC_INSTANCE_TAG"] = _TAG + "-restart"
    holder = SingleInstanceGuard()
    check(holder.try_run() is True, "restart 场景：持有者先拿到所有权")
    blocked = SingleInstanceGuard()
    check(not blocked.mutex.acquire(), "restart 场景：未释放前新实例被拒绝")
    holder.release()
    after = SingleInstanceGuard()
    check(after.try_run() is True, "release 后新实例可以取得所有权（restart 场景）")
    after.release()

    if sys.platform.startswith("win"):
        print("▶ 跨进程互斥与重复启动的句柄回收")
        from clipsync_win.singleinstance import _NamedMutex
        name = "ClipSync.Test." + uuid.uuid4().hex
        owner = _NamedMutex(name)
        check(owner.acquire(), "独立名称的首个互斥量取得成功")
        code = ("import sys; sys.path.insert(0, sys.argv[1]); "
                "from clipsync_win.singleinstance import _NamedMutex; "
                "g=_NamedMutex(sys.argv[2]); sys.exit(0 if g.acquire() else 3)")
        command = [sys.executable, "-c", code, os.path.join(ROOT, "client", "windows"), name]
        blocked_result = subprocess.run(command, timeout=15)
        check(blocked_result.returncode == 3, "另一进程不能取得已存在的互斥量")
        local_blocked = _NamedMutex(name)
        check(not local_blocked.acquire() and local_blocked._handle is None,
              "重复打开的句柄立即关闭")
        owner.release()
        allowed_result = subprocess.run(command, timeout=15)
        check(allowed_result.returncode == 0, "释放后另一进程可以取得互斥量")

    if sys.platform.startswith("win"):
        from unittest.mock import patch
        from PyQt6.QtCore import QEventLoop, QTimer
        from clipsync_win import singleinstance as instance_mod
        with tempfile.TemporaryDirectory(prefix="clipsync-instance-") as install:
            os.environ["CLIPSYNC_INSTANCE_TAG"] = _TAG + "-race"
            with patch.object(instance_mod.paths, "install_dir", return_value=install):
                racing = SingleInstanceGuard()
                check(racing.mutex.acquire(), "竞争场景先持有目录互斥量")
                received = []
                code = ("import sys; sys.path[:0]=sys.argv[1:3]; "
                        "from PyQt6.QtWidgets import QApplication; "
                        "from clipsync_win import singleinstance as m; "
                        "m.paths.install_dir=lambda:sys.argv[3]; "
                        "app=QApplication([]); g=m.SingleInstanceGuard(); "
                        "sys.exit(1 if g.try_run() else 0)")
                other_install = str(Path(install) / "other")
                os.mkdir(other_install)
                child_env = dict(os.environ, USERNAME="another-name")
                child = subprocess.Popen([sys.executable, "-c", code, os.path.join(ROOT, "client"),
                                          os.path.join(ROOT, "client", "windows"), other_install],
                                         env=child_env)
                loop = QEventLoop()
                QTimer.singleShot(700, lambda: racing._server.listen(racing.key))
                QTimer.singleShot(2500, loop.quit)
                loop.exec()
                check(child.wait(timeout=10) == 0 and racing._activation_pending and not received,
                      "跨目录、不同 USERNAME 的进程等待监听并排队唤醒")
                racing.set_activation_handler(lambda: received.append(True))
                check(received == [True] and not racing._activation_pending,
                      "启动完成后派发排队唤醒")
                silent = SingleInstanceGuard()
                check(not silent.try_run(activate=False) and received == [True],
                      "静默重复启动不会发送唤醒")
                racing.release()
                absent = SingleInstanceGuard()
                check(absent.mutex.acquire(), "无监听测试持有互斥量")
                no_ack = subprocess.run([sys.executable, "-c", code, os.path.join(ROOT, "client"),
                                         os.path.join(ROOT, "client", "windows"), install],
                                        timeout=10, capture_output=True)
                check(no_ack.returncode != 0 and b"RuntimeError" in no_ack.stderr,
                      "没有监听或确认时不能误报唤醒成功")
                absent.release()
            os.environ["CLIPSYNC_INSTANCE_TAG"] = ""
            with patch.object(instance_mod.paths, "install_dir", return_value=install), \
                 patch.object(instance_mod, "APP_MUTEX", "ClipSync.Test." + uuid.uuid4().hex):
                guard = SingleInstanceGuard()
                check(guard.try_run() and bool(guard._installer_handle), "持有安装器检测句柄")
                marker = instance_mod._NamedMutex(instance_mod.APP_MUTEX)
                check(not marker.acquire(), "检测名对其他进程可见")
                guard.release()
                check(marker.acquire(), "退出释放安装器检测句柄")
                legacy_blocked = SingleInstanceGuard()
                try:
                    legacy_blocked.try_run()
                except RuntimeError as exc:
                    check("旧版" in str(exc), "旧版标记存在时拒绝启动")
                else:
                    check(False, "旧版标记存在时拒绝启动")
                    legacy_blocked.release()
                from clipsync_win import app as app_mod
                with patch.object(app_mod.paths, "migrate_legacy") as migrate, \
                     patch.object(app_mod, "_reset_local_data") as reset, \
                     patch.object(app_mod, "emit") as emit:
                    result = app_mod.main(["--reset"])
                    check(result == 1 and not migrate.called and not reset.called
                          and "旧版" in emit.call_args.args[0],
                          "重置检测旧版后拒绝修改数据并提示退出")
                with patch.object(app_mod.paths, "migrate_legacy") as migrate, \
                     patch.object(app_mod.logging_setup, "setup") as setup, \
                     patch.object(app_mod, "QApplication", return_value=app), \
                     patch.object(app_mod.dialog, "error") as error:
                    result = app_mod.main([])
                    check(result == 1 and not migrate.called and not setup.called
                          and "旧版" in error.call_args.args[2],
                          "普通启动检查旧版早于迁移和日志初始化")
                marker.release()

    test_exe = os.environ.get("CLIPSYNC_TEST_EXE")
    if test_exe and sys.platform.startswith("win"):
        from PyQt6.QtCore import QEventLoop, QTimer
        from PyQt6.QtNetwork import QLocalSocket
        print("▶ 隔离打包程序重复启动")
        with tempfile.TemporaryDirectory(prefix="clipsync-exe-instance-") as data:
            tag = "singleinstance-" + uuid.uuid4().hex
            env = dict(os.environ, CLIPSYNC_INSTANCE_TAG=tag,
                       CLIPSYNC_DATA_DIR=data, CLIPSYNC_CONFIG_DIR=str(Path(data) / "config"),
                       CLIPSYNC_REGISTRY_SANDBOX=str(Path(data) / "registry.json"))
            from unittest.mock import patch
            with patch.dict(os.environ, {"CLIPSYNC_INSTANCE_TAG": tag}):
                key = SingleInstanceGuard().key
            first_exe = subprocess.Popen([test_exe, "--silent"], env=env,
                                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            try:
                connected = False
                for _ in range(60):
                    sock = QLocalSocket()
                    sock.connectToServer(key)
                    if sock.waitForConnected(200):
                        connected = True
                        sock.disconnectFromServer()
                        break
                    if first_exe.poll() is not None:
                        break
                    delay = QEventLoop()
                    QTimer.singleShot(100, delay.quit)
                    delay.exec()
                check(connected, "首个打包进程启动并监听")
                if connected:
                    second_exe = subprocess.run([test_exe, "--silent"], env=env,
                                                capture_output=True, timeout=15)
                    check(first_exe.poll() is None and second_exe.returncode == 0,
                          "重复启动后首进程仍运行，第二进程退出")
            finally:
                if first_exe.poll() is None:
                    first_exe.terminate()
                first_exe.wait(timeout=15)

    print()
    if FAIL:
        print(f"未通过 {len(FAIL)} 项")
        return 1
    print(f"全部通过 ✅（{len(PASS)} 项）")
    return 0


if __name__ == "__main__":
    sys.exit(main())