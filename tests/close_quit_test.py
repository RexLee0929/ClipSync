#!/usr/bin/env python3
"""关窗行为验证（规范：关闭按钮去留由「最小化到托盘」开关决定）。

    .venv/Scripts/python.exe tests/close_quit_test.py

背景（实测踩过）：app.setQuitOnLastWindowClosed(False) 之后，只 close()
不会退出进程 —— 不管开关怎么设，程序都会留在托盘里。
这里用 offscreen 环境把两种关法都跑一遍：
  * minimize_to_tray=True  → 窗口隐藏、进程仍在（托盘驻留）；
  * minimize_to_tray=False → closeEvent 显式 controller.quit()，事件循环退出。
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "client"))
sys.path.insert(0, str(ROOT / "client" / "windows"))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("CLIPSYNC_NO_MSGBOX", "1")
os.environ.setdefault("CLIPSYNC_INSTANCE_TAG", "closetest")

from PyQt6.QtCore import QTimer  # noqa: E402
from PyQt6.QtWidgets import QApplication  # noqa: E402

from clipsync_win import theme  # noqa: E402
from clipsync_win.app import Controller, _app_icon  # noqa: E402
from _fake_registry import install as install_fake_registry  # noqa: E402

install_fake_registry()

PASS, FAIL = [], []


def check(cond, msg):
    (PASS if cond else FAIL).append(msg)
    print(("  [OK]   " if cond else "  [FAIL] ") + msg)


def run_case(minimize: bool, tray_available: bool) -> dict:
    """返回 {窗口隐藏, 事件循环提前退出}。

    minimize=False 时 exec() 应在关窗后立即返回（关窗即退出），
    后续定时器不再触发 —— 所以用「exec 返回了」本身当判据。
    """
    result = {"hidden": None, "loop_exited": True}
    # loop_exited 乐观置 True：若 exec 在 fallback 定时器之前就返回，
    # 说明是「关窗即退出」；只有走到 fallback（900ms 事件循环还活着）
    # 才把它翻成 False。

    app = QApplication.instance() or QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    data = Path(tempfile.mkdtemp(prefix="clipsync-close-"))
    os.environ["CLIPSYNC_DATA_DIR"] = str(data)
    os.environ["CLIPSYNC_CONFIG_DIR"] = str(data / "config")
    theme.Theme.build(_app_icon())
    app.setStyleSheet(theme.Theme.stylesheet())

    ctrl = Controller(app)
    ctrl.settings.minimize_to_tray = minimize
    ctrl.tray_available = tray_available
    ctrl.window.show()
    app.processEvents()

    def do_close():
        ctrl.window.close()

    def fallback():
        # minimize=True 时事件循环不该自己退出；到点手动收尾
        result["loop_exited"] = False
        app.quit()

    fallback_timer = QTimer()
    fallback_timer.setSingleShot(True)
    fallback_timer.timeout.connect(fallback)
    QTimer.singleShot(300, do_close)
    fallback_timer.start(900)
    app.exec()
    fallback_timer.stop()
    # 能走到这里 = exec 返回了（关窗退出，或 fallback 兜底）
    result["hidden"] = not ctrl.window.isVisible()
    return result


def run_tray_quit_case(visible: bool) -> dict:
    """触发真实托盘菜单动作，检测事件循环是否被首次点击结束。"""
    from clipsync_win import menu

    app = QApplication.instance() or QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    data = Path(tempfile.mkdtemp(prefix="clipsync-tray-quit-"))
    os.environ["CLIPSYNC_DATA_DIR"] = str(data)
    os.environ["CLIPSYNC_CONFIG_DIR"] = str(data / "config")
    theme.Theme.build(_app_icon())
    ctrl = Controller(app)
    ctrl.settings.minimize_to_tray = True
    if visible:
        ctrl.window.show()
    app.processEvents()
    result = {"timed_out": False, "triggered": 0}

    def click_quit():
        result["triggered"] += 1
        ctrl.tray_builder.actions[menu.QUIT].trigger()

    def fallback():
        result["timed_out"] = True
        app.exit()

    fallback_timer = QTimer()
    fallback_timer.setSingleShot(True)
    fallback_timer.timeout.connect(fallback)
    QTimer.singleShot(100, click_quit)
    fallback_timer.start(900)
    app.exec()
    fallback_timer.stop()
    return result


def subprocess_tray_quit(visible: bool) -> int:
    """单独进程验证一次托盘动作后进程真正结束。"""
    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    data = Path(tempfile.mkdtemp(prefix="clipsync-tray-process-"))
    os.environ["CLIPSYNC_DATA_DIR"] = str(data)
    os.environ["CLIPSYNC_CONFIG_DIR"] = str(data / "config")
    ctrl = Controller(app)
    ctrl.settings.minimize_to_tray = True
    if visible:
        ctrl.window.show()
    from clipsync_win import menu
    QTimer.singleShot(100, ctrl.tray_builder.actions[menu.QUIT].trigger)
    return app.exec()


def subprocess_busy_quit() -> int:
    """独立进程中验证退出会等待真实 QThread，且普通上传回调不再执行。"""
    import threading

    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    data = Path(tempfile.mkdtemp(prefix="clipsync-busy-quit-"))
    os.environ["CLIPSYNC_DATA_DIR"] = str(data)
    os.environ["CLIPSYNC_CONFIG_DIR"] = str(data / "config")
    ctrl = Controller(app)
    gate = threading.Event()
    state = {"finished": False, "callback": False, "waited": False}

    def work():
        if not gate.wait(5):
            raise RuntimeError("worker timed out")
        state["finished"] = True
        return None

    ctrl.pool.submit(work, on_done=lambda _: state.update(callback=True))
    QTimer.singleShot(50, ctrl.quit)
    def release():
        state["waited"] = ctrl._quitting and not state["finished"]
        gate.set()
    QTimer.singleShot(200, release)
    QTimer.singleShot(5000, app.exit)
    app.exec()
    return 0 if state == {"finished": True, "callback": False, "waited": True} and not ctrl.pool._live else 1


def main() -> int:
    print("▶ 关窗 = 驻留托盘（minimize_to_tray=True）")
    r = run_case(True, True)
    check(r["hidden"], "窗口已隐藏")
    check(not r["loop_exited"], "事件循环仍在跑（进程驻留托盘）")

    print("▶ 关窗 = 退出程序（minimize_to_tray=False）")
    r = run_case(False, False)
    check(r["hidden"], "窗口已关闭")
    check(r["loop_exited"] and r["hidden"], "事件循环随即退出（进程结束，托盘不留图标）")

    r = run_case(True, False)
    check(r["loop_exited"] and r["hidden"], "托盘不可用时即使设置驻留也正常退出")

    for visible in (True, False):
        print(f"▶ 托盘退出（主窗口{'显示' if visible else '隐藏'}）")
        r = run_tray_quit_case(visible)
        check(r["triggered"] == 1 and not r["timed_out"], "单次退出动作结束事件循环")
        try:
            child = subprocess.run([sys.executable, __file__, "--tray-child",
                                    "visible" if visible else "hidden"], timeout=10)
            check(child.returncode == 0, "单次退出动作后独立进程结束")
        except subprocess.TimeoutExpired:
            check(False, "单次退出动作后独立进程结束")

    print("▶ 后台任务运行期间退出（独立进程）")
    try:
        child = subprocess.run([sys.executable, __file__, "--busy-child"], timeout=10)
        check(child.returncode == 0, "等待任务结束且不触发普通回调后退出")
    except subprocess.TimeoutExpired:
        check(False, "等待任务结束且不触发普通回调后退出")

    print()
    if FAIL:
        print(f"未通过 {len(FAIL)} 项")
        return 1
    print(f"全部通过 ✅（{len(PASS)} 项）")
    return 0


if __name__ == "__main__":
    if len(sys.argv) == 2 and sys.argv[1] == "--busy-child":
        sys.exit(subprocess_busy_quit())
    if len(sys.argv) == 3 and sys.argv[1] == "--tray-child":
        sys.exit(subprocess_tray_quit(sys.argv[2] == "visible"))
    sys.exit(main())
