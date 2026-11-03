#!/usr/bin/env python3
"""实机复现：真实 windows 平台 + 真事件循环，截取屏幕上真实绘制的菜单。

    .venv/Scripts/python.exe tools/menu_icon_probe.py [输出目录]

对比多个图标构造方案在 1.5 屏上的实际绘制尺寸（量「退出」的 X 字形，
其占满 viewBox 的 12/24=0.5，可反推图标实际绘制大小）。窗口闪现约 2 秒。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "client"))
sys.path.insert(0, str(ROOT / "client" / "windows"))
os.environ.pop("QT_QPA_PLATFORM", None)          # 强制真实平台

from PyQt6.QtCore import QPoint, QTimer  # noqa: E402
from PyQt6.QtGui import QGuiApplication, QIcon, QPixmap  # noqa: E402
from PyQt6.QtWidgets import QApplication, QMenu  # noqa: E402

from clipsync_win import icons  # noqa: E402
from clipsync_win import theme  # noqa: E402

OUT = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "build" / "menu-probe"


def variant_a(name: str) -> QIcon:
    """现状：1x/1.5x/2x 三档 DPR 变体。"""
    return icons.icon(name, "#1B1B1B", 16)


def variant_b(name: str) -> QIcon:
    """单张：按当前屏幕 dpr 渲染一张并标记 DPR。"""
    return QIcon(icons.pixmap(name, "#1B1B1B", 16))


def variant_c(name: str) -> QIcon:
    """旧版：只有 1x，无 DPR 标记。"""
    return QIcon(icons.pixmap(name, "#1B1B1B", 16, dpr=1.0))


def variant_d(name: str) -> QIcon:
    """2x 大图、无 DPR 标记：交给引擎按需平滑缩小。"""
    return QIcon(icons.pixmap(name, "#1B1B1B", 32, dpr=1.0))


VARIANTS = [("a-multi-dpr", variant_a), ("b-single-dpr", variant_b),
            ("c-plain-1x", variant_c), ("d-2x-noflag", variant_d)]


def measure(path: Path, label: str) -> None:
    img_path = path / f"probe-{label}.png"
    img = img_path and __import__("PyQt6.QtGui", fromlist=["QImage"]).QImage(str(img_path))
    H = img.height()
    rows = []
    for yy in range(H):
        xs = [x for x in range(0, 80) if img.pixelColor(x, yy).lightness() < 200]
        if xs:
            rows.append((yy, min(xs), max(xs)))
    boxes = []
    for yy, x0, x1 in rows:
        if boxes and yy == boxes[-1][3] + 1:
            b = boxes[-1]
            boxes[-1] = (b[0], b[1], max(b[2], x1), yy)
        else:
            boxes.append((x0, yy, x1, yy))
    # 「退出」是最后一个块
    if boxes:
        b = boxes[-1]
        w, h = b[2] - b[0] + 1, b[3] - b[1] + 1
        # X 字形 = 0.5 × 图标位图；1.5 屏上图标位图应为 24 物理px → X 高≈12+AA
        est = h / 0.5
        print(f"    [{label}] X字形 {w}×{h}px → 反推图标位图 ≈ {est:.0f}px"
              f"（期望 24）{'  ← 偏大!' if est > 28 else ''}")


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    app = QApplication(sys.argv)
    app.setStyleSheet(theme.Theme.stylesheet())
    scr = QGuiApplication.primaryScreen()
    print("屏幕缩放 dpr =", scr.devicePixelRatio())

    step = {"i": 0}

    def run():
        if step["i"] >= len(VARIANTS):
            app.quit()
            return
        label, mk = VARIANTS[step["i"]]

        menu = QMenu()
        for nm in ("upload", "file", "refresh", "close"):
            act = menu.addAction(nm)
            act.setIcon(mk(nm))
        menu.popup(QPoint(80, 80))

        def snap():
            geo = menu.frameGeometry().adjusted(-8, -8, 8, 8)
            shot = scr.grabWindow(0, geo.x(), geo.y(), geo.width(), geo.height())
            shot.toImage().save(str(OUT / f"probe-{label}.png"))
            menu.hide()
            menu.deleteLater()
            measure(OUT, label)
            step["i"] += 1
            QTimer.singleShot(150, run)

        QTimer.singleShot(350, snap)

    QTimer.singleShot(100, run)
    app.exec()
    return 0


if __name__ == "__main__":
    sys.exit(main())
