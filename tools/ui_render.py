#!/usr/bin/env python3
"""离屏渲染主窗口 / 菜单 / 关于框，产出 PNG 供人工核对（规范 §九）。

    .venv/Scripts/python.exe tools/ui_render.py [输出目录]

离屏平台没有系统字体库，这里手动挂载雅黑，否则整屏方块。
"""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "client"))
sys.path.insert(0, str(ROOT / "client" / "windows"))

_TMP = ROOT / "build" / "render-env"
os.environ.setdefault("CLIPSYNC_CONFIG_DIR", str(_TMP / "config"))
os.environ.setdefault("CLIPSYNC_DATA_DIR", str(_TMP / "data"))

from PyQt6.QtCore import QPoint  # noqa: E402
from PyQt6.QtGui import QFont, QFontDatabase, QPixmap  # noqa: E402
from PyQt6.QtWidgets import QApplication  # noqa: E402

from clipsync_core.client import ItemMeta  # noqa: E402
from clipsync_core.framing import KIND_FILE, KIND_IMAGE, KIND_TEXT, Preview  # noqa: E402
from clipsync_win import theme  # noqa: E402
from clipsync_win.about import AboutDialog  # noqa: E402
from clipsync_win.app import Controller, _app_icon  # noqa: E402


def load_fonts(app):
    for p in ("C:/Windows/Fonts/msyh.ttc", "C:/Windows/Fonts/msyhbd.ttc"):
        try:
            QFontDatabase.addApplicationFont(p)
        except Exception:
            pass
    app.setFont(QFont("Microsoft YaHei UI", 9))


def _fake_thumb_bytes(w: int = 160, h: int = 90) -> bytes:
    """造一张渐变图（JPEG 字节），用来核对列表缩略图与预览大图。"""
    from PyQt6.QtCore import QBuffer, QByteArray, QIODevice, QRect
    from PyQt6.QtGui import QColor, QImage, QLinearGradient, QPainter

    img = QImage(w, h, QImage.Format.Format_RGB32)
    grad = QLinearGradient(0, 0, w, h)
    grad.setColorAt(0.0, QColor("#1B8F72"))
    grad.setColorAt(1.0, QColor("#2A6FB0"))
    p = QPainter(img)
    p.fillRect(QRect(0, 0, w, h), grad)
    p.setPen(QColor("#FFFFFF"))
    p.drawRect(int(w * 0.15), int(h * 0.24), int(w * 0.7), int(h * 0.5))
    p.end()
    ba = QByteArray()
    buf = QBuffer(ba)
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    img.save(buf, "JPG", 70)
    buf.close()
    return bytes(ba.data())


def _fake_thumb(w: int = 160, h: int = 90) -> str:
    """base64 JPEG 版（Preview.thumb_b64 用的就是这个编码）。"""
    import base64

    return base64.b64encode(_fake_thumb_bytes(w, h)).decode("ascii")


def main() -> int:
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "build" / "ui"
    out.mkdir(parents=True, exist_ok=True)

    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    load_fonts(app)
    theme.Theme.build(_app_icon())
    app.setStyleSheet(theme.Theme.stylesheet())

    ctrl = Controller(app)
    win = ctrl.window
    win.resize(1180, 760)

    now = int(time.time())
    items = [
        ItemMeta("id-1", 148, now - 45, now + 86400),
        ItemMeta("id-2", 52341, now - 360, now + 6 * 3600),
        ItemMeta("id-3", 1048576 * 3, now - 7200, now + 86400 * 3),
        ItemMeta("id-4", 2048, now - 90000, now + 200),
        ItemMeta("id-5", 74000, now - 300, now + 86400),
    ]
    previews = {
        "id-1": Preview(kind=KIND_TEXT, name="", mime="text/plain",
                        snippet="ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAI… rex@studio"),
        "id-2": Preview(kind=KIND_IMAGE, name="截图 2026-10-30.png", mime="image/png",
                        snippet="", width=1920, height=1080, thumb_b64=_fake_thumb(160, 90)),
        "id-3": Preview(kind=KIND_FILE, name="季度报告.pdf", mime="application/pdf", snippet=""),
        "id-4": Preview(kind=KIND_TEXT, name="", mime="text/plain",
                        snippet="临时验证码 8848（1 分钟后失效）"),
        # 竖图：验证缩略图是「铺满后居中裁切」而不是压成一条竖线
        "id-5": Preview(kind=KIND_IMAGE, name="竖屏截图.png", mime="image/png",
                        snippet="", width=748, height=1088, thumb_b64=_fake_thumb(108, 160)),
    }
    win.set_rows(items, previews)
    win.table.selectRow(0)
    win.set_connection("https://clipsync.example.com", "rex · 5 条", "已用 412 KB / 256.0 MB")
    win.set_server_version("0.1.0", 1)
    win.set_latency(23)
    win.set_logged_in(True)
    win.set_phase("就绪")
    win.set_params("https://clipsync.example.com　自动上传 开　默认有效期 1天0小时")

    win.show()
    app.processEvents()
    print("主窗口 →", _save(win.grab(), out / "main-window.png"))

    # 菜单弹层：验证"真的能打开" + 图标列 / 快捷键列 / 勾选样式
    try:
        bar = win.menuBar()
        bar.actions()[0].menu().popup(win.mapToGlobal(QPoint(8, 32)))
        app.processEvents()
        menu = bar.actions()[0].menu()
        print("菜单 →", _save(menu.grab(), out / "menu.png"))
        menu.hide()

        # 查看菜单（勾选项：图标列应显示强调色勾）
        win.sync_checks(True, False, True)
        view = bar.actions()[2].menu()
        view.popup(win.mapToGlobal(QPoint(220, 32)))
        app.processEvents()
        print("查看菜单 →", _save(view.grab(), out / "menu-check.png"))
        view.hide()
    except Exception as e:
        print("菜单渲染跳过：", e)

    # 单击「内容预览」的浮层：文本看全文
    try:
        win.overlay.show_text("ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAI\n"
                              "这是一段完整正文，列表里只露开头几个字，单击预览看全文。\n"
                              "双击仍然是「取回并复制」。")
        app.processEvents()
        print("预览/文本 →", _save(win.grab(), out / "preview-text.png"))
        win.overlay.close_overlay()

        pm = QPixmap()
        pm.loadFromData(_fake_thumb_bytes(1280, 720))
        win.overlay.show_image(pm)
        app.processEvents()
        print("预览/图片 →", _save(win.grab(), out / "preview-image.png"))
        win.overlay.close_overlay()
    except Exception as e:
        print("预览浮层渲染跳过：", e)

    # 设置窗口：启动与存储页
    try:
        from clipsync_win.ui import SettingsDialog

        dlg = SettingsDialog(win, ctrl.settings, ctrl)
        dlg.tabs.setCurrentIndex(2)
        dlg.resize(600, 580)
        dlg.show()
        app.processEvents()
        print("设置 →", _save(dlg.grab(), out / "settings.png"))
        dlg.tabs.setCurrentIndex(1)
        app.processEvents()
        print("设置/同步 →", _save(dlg.grab(), out / "settings-sync.png"))
        dlg.tabs.setCurrentIndex(0)
        app.processEvents()
        print("设置/服务器 →", _save(dlg.grab(), out / "settings-server.png"))
        dlg.close()
    except Exception as e:
        print("设置渲染跳过：", e)

    dlg = AboutDialog(win)
    dlg.show()
    app.processEvents()
    print("关于框 →", _save(dlg.grab(), out / "about.png"), f"{dlg.width()}×{dlg.height()}")

    # 自绘对话框（规范 §七.2）：原生标题栏 + DWM 定制 + 派生色按钮
    try:
        from clipsync_win.dialog import DialogBase

        d2 = DialogBase(win, 420)
        d2.build("删除这条内容",
                 "服务端上的密文会立即销毁，无法恢复。",
                 icon="question", semantic="#C42B1C",
                 buttons=(("删除", "primary", d2.accept),
                          ("取消", "secondary", d2.reject)))
        d2.show()
        app.processEvents()
        print("自绘对话框 →", _save(d2.grab(), out / "dialog.png"),
              f"{d2.width()}×{d2.height()}")
        d2.close()
    except Exception as e:
        print("对话框渲染跳过：", e)

    # 提示条（规范 §七.5，样式对齐 OAIRouter 的 Toast；现在是主窗口里的浮层）
    try:
        from clipsync_win import toast

        for tag, text, level in (
            ("toast", "已上传：文本 · 148 字节", "ok"),
            ("toast-info", "日志目录：%LOCALAPPDATA%\\ClipSync\\logs", "info"),
            ("toast-warn", "ClipSync 未登录：TLS 校验失败，请右键托盘图标 → 账号 / 服务器", "warn"),
        ):
            t = toast.Toast()
            t.set_text(text, level)
            t.show()
            app.processEvents()
            t._fade.stop()
            t._effect.setOpacity(1.0)      # 抓图时把淡入停掉，否则抓到 0% 那一帧
            app.processEvents()
            print(f"提示条 → {_save(t.grab(), out / f'{tag}.png')} {t.width()}×{t.height()}")
            t.close()
    except Exception as e:
        print("提示条渲染跳过：", e)

    print("配色：accent=%s dark=%s soft=%s (H=%.3f S=%.3f)"
          % (theme.Theme.accent, theme.Theme.accent_dark, theme.Theme.accent_soft,
             theme.Theme.seed_h, theme.Theme.seed_s))
    return 0


def _save(pixmap, path: Path) -> str:
    pixmap.save(str(path))
    return f"{path} ({pixmap.width()}×{pixmap.height()})"


if __name__ == "__main__":
    sys.exit(main())
