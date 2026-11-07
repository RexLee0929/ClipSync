"""24 栅格线性图标（《图标规范》Rex Lee 偏好版）。

素材唯一来源：`icons/Unified/svg/`（205 个，24×24 栅格、`stroke="currentColor"`、
笔宽标称 1.4、线端线角圆头圆角、圆角基准 2.4）。**不在这里手画图标**。

本文件只有一张表 + 一个取图函数：
    表  `TABLE`：键 → ((路径 d, 是否实心), …)，只有几何，没有颜色、没有尺寸；
    函数 `pixmap()`：尺寸 → 缩放比（恒为 尺寸/24）、尺寸 → 笔宽（stroke_for）。

颜色三个来源（规范 §四）：正文色（跟随文字）、强调色（由 app.ico 派生，见 theme.Theme.accent）、
语义色（错误 / 警告，theme.ERROR / theme.WARN）。图标与文字同源同值。

换素材：跑 `tools/gen_icons.py`（读素材 → 重写下面的 TABLE 段），不要手改路径。
"""

from __future__ import annotations

import logging
import os
import re
from typing import Dict, Tuple

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QColor, QGuiApplication, QIcon, QPainter, QPainterPath, QPen, QPixmap

#: 键 → ((路径 d, 是否实心), …)。只存几何：颜色、尺寸都由调用方给。
#: 键名 = 素材文件名；改键名 = 改所有调用点，所以只有语义真的变了才改名。
TABLE: Dict[str, Tuple[Tuple[str, bool], ...]] = {
    "about": (
        ("M12 3C16.9706 3 21 7.02944 21 12C21 16.9706 16.9706 21 12 21C7.02944 21 3 16.9706 3 12C3 7.02944 7.02944 3 12 3Z", False),
        ("M12 3v3.2M12 17.8V21M3 12h3.2M17.8 12H21", False),
        ("M12 11v5.5", False),
        ("M12 8h.01", False),
    ),
    "align-center": (
        ("M3.5 5.5h17M6.5 10h11M3.5 14.5h17M6.5 19h11", False),
    ),
    "align-left": (
        ("M3.5 5.5h17M3.5 10h11M3.5 14.5h17M3.5 19h11", False),
    ),
    "align-right": (
        ("M3.5 5.5h17M9.5 10h11M3.5 14.5h17M9.5 19h11", False),
    ),
    "cache": (
        ("M8.68 6.5L15.32 6.5C16.2478 6.5 17 7.25216 17 8.18L17 15.82C17 16.7478 16.2478 17.5 15.32 17.5L8.68 17.5C7.75216 17.5 7 16.7478 7 15.82L7 8.18C7 7.25216 7.75216 6.5 8.68 6.5Z", False),
        ("M10 3v3.5M14 3v3.5M10 17.5V21M14 17.5V21", False),
        ("M3 9.5h4M3 14.5h4M17 9.5h4M17 14.5h4", False),
    ),
    "check": (
        ("M4.5 12.5l5 5L19.5 7", False),
    ),
    "chevron-right": (
        ("M9 5.5L15.5 12 9 18.5", False),
    ),
    "clean": (
        ("M8 20A1.5 1.5 0 0 1 5.44 18.94L4.86 18.36A1.92 1.92 0 0 1 4.86 15.64L12.14 8.36A1.92 1.92 0 0 1 14.86 8.36L18.14 11.64A1.92 1.92 0 0 1 17.93 14.1L10.73 19.14A1.5 1.5 0 0 1 8 20Z", False),
        ("M8.6 12.9l5.4 5.4", False),
        ("M3 22h18", False),
    ),
    "copy": (
        ("M11.4 9L18.6 9C19.9255 9 21 10.0745 21 11.4L21 18.6C21 19.9255 19.9255 21 18.6 21L11.4 21C10.0745 21 9 19.9255 9 18.6L9 11.4C9 10.0745 10.0745 9 11.4 9Z", False),
        ("M15 9V5a1 1 0 0 0-1-1H5a1 1 0 0 0-1 1v9a1 1 0 0 0 1 1h3", False),
    ),
    "db": (
        ("M12 3c-4.4 0-8 1.35-8 3v12c0 1.65 3.6 3 8 3s8-1.35 8-3V6c0-1.65-3.6-3-8-3z", False),
        ("M4 6c0 1.65 3.6 3 8 3s8-1.35 8-3", False),
        ("M4 12c0 1.65 3.6 3 8 3s8-1.35 8-3", False),
    ),
    "download": (
        ("M12 4v12.5", False),
        ("M7 11.5l5 5 5-5", False),
        ("M4 17.5v2A1.5 1.5 0 0 0 5.5 21h13a1.5 1.5 0 0 0 1.5-1.5v-2", False),
    ),
    "error": (
        ("M12 3C16.9706 3 21 7.02944 21 12C21 16.9706 16.9706 21 12 21C7.02944 21 3 16.9706 3 12C3 7.02944 7.02944 3 12 3Z", False),
        ("M12 7.4v6", False),
        ("M12 17h.01", False),
    ),
    "file-text": (
        ("M5 5.4A2.4 2.4 0 0 1 7.4 3L14 3L19 8L19 18.6A2.4 2.4 0 0 1 16.6 21L7.4 21A2.4 2.4 0 0 1 5 18.6Z", False),
        ("M14 3v5h5", False),
        ("M8.5 12.5h6M8.5 16h4", False),
    ),
    "file": (
        ("M5 5.4A2.4 2.4 0 0 1 7.4 3L14 3L19 8L19 18.6A2.4 2.4 0 0 1 16.6 21L7.4 21A2.4 2.4 0 0 1 5 18.6Z", False),
        ("M14 3v5h5", False),
    ),
    "folder": (
        ("M3 9.4A2.4 2.4 0 0 1 5.4 7L7.59 7A1.41 1.41 0 0 1 10 8L10 8A1.41 1.41 0 0 0 12.41 9L18.6 9A2.4 2.4 0 0 1 21 11.4L21 17.6A2.4 2.4 0 0 1 18.6 20L5.4 20A2.4 2.4 0 0 1 3 17.6Z", False),
    ),
    "image": (
        ("M5.4 4.5L18.6 4.5C19.9255 4.5 21 5.57452 21 6.9L21 17.1C21 18.4255 19.9255 19.5 18.6 19.5L5.4 19.5C4.07452 19.5 3 18.4255 3 17.1L3 6.9C3 5.57452 4.07452 4.5 5.4 4.5Z", False),
        ("M3 15.5l4.5-4.5 4 4 3-3 6.5 6.5", False),
        ("M8.6 7.9C9.20751 7.9 9.7 8.39249 9.7 9C9.7 9.60751 9.20751 10.1 8.6 10.1C7.99249 10.1 7.5 9.60751 7.5 9C7.5 8.39249 7.99249 7.9 8.6 7.9Z", False),
    ),
    "info": (
        ("M12 3C16.9706 3 21 7.02944 21 12C21 16.9706 16.9706 21 12 21C7.02944 21 3 16.9706 3 12C3 7.02944 7.02944 3 12 3Z", False),
        ("M12 11.2v5.8", False),
        ("M12 7.8h.01", False),
    ),
    "list": (
        ("M8.5 6h12.5M8.5 12h12.5M8.5 18h12.5", False),
        ("M4 6h.01", False),
        ("M4 12h.01", False),
        ("M4 18h.01", False),
    ),
    "lock": (
        ("M6.4 10.5L17.6 10.5C18.9255 10.5 20 11.5745 20 12.9L20 18.6C20 19.9255 18.9255 21 17.6 21L6.4 21C5.07452 21 4 19.9255 4 18.6L4 12.9C4 11.5745 5.07452 10.5 6.4 10.5Z", False),
        ("M8 10.5V7a4 4 0 0 1 8 0v3.5", False),
        ("M12 15v2.5", False),
    ),
    "mail": (
        ("M5.4 5.5L18.6 5.5C19.9255 5.5 21 6.57452 21 7.9L21 16.1C21 17.4255 19.9255 18.5 18.6 18.5L5.4 18.5C4.07452 18.5 3 17.4255 3 16.1L3 7.9C3 6.57452 4.07452 5.5 5.4 5.5Z", False),
        ("M3.4 7.2l7.4 5.3a2 2 0 0 0 2.4 0l7.4-5.3", False),
    ),
    "power": (
        ("M12 3.5v8", False),
        ("M7.8 6.8a7 7 0 1 0 8.4 0", False),
    ),
    "question": (
        ("M12 3C16.9706 3 21 7.02944 21 12C21 16.9706 16.9706 21 12 21C7.02944 21 3 16.9706 3 12C3 7.02944 7.02944 3 12 3Z", False),
        ("M9.6 9.6a2.5 2.5 0 1 1 3.4 2.3c-.6.3-.9.8-.9 1.5v.7", False),
        ("M12 16.8h.01", False),
    ),
    "refresh": (
        ("M20 12a8 8 0 1 1-2.4-5.7", False),
        ("M20 4.5V10h-5.5", False),
    ),
    "save-as": (
        ("M4 5.4A2.4 2.4 0 0 1 6.4 3L14 3L20 9L20 18.6A2.4 2.4 0 0 1 17.6 21L6.4 21A2.4 2.4 0 0 1 4 18.6Z", False),
        ("M14 3v6h6", False),
        ("M12 11v6M9.5 14l2.5 2.5L14.5 14", False),
    ),
    "server": (
        ("M5.4 4L18.6 4C19.9255 4 21 5.07452 21 6.4L21 8.6C21 9.92548 19.9255 11 18.6 11L5.4 11C4.07452 11 3 9.92548 3 8.6L3 6.4C3 5.07452 4.07452 4 5.4 4Z", False),
        ("M5.4 13L18.6 13C19.9255 13 21 14.0745 21 15.4L21 17.6C21 18.9255 19.9255 20 18.6 20L5.4 20C4.07452 20 3 18.9255 3 17.6L3 15.4C3 14.0745 4.07452 13 5.4 13Z", False),
        ("M7 7.5h.01", False),
        ("M7 16.5h.01", False),
    ),
    "settings": (
        ("M3.5 7.5h10.5M18 7.5h2.5", False),
        ("M3.5 16.5h3M10.5 16.5h10", False),
        ("M16 5v5", False),
        ("M8 14v5", False),
    ),
    "success": (
        ("M12 3C16.9706 3 21 7.02944 21 12C21 16.9706 16.9706 21 12 21C7.02944 21 3 16.9706 3 12C3 7.02944 7.02944 3 12 3Z", False),
        ("M8 12.2l2.9 2.9L16.2 9", False),
    ),
    "text": (
        ("M5 6h14", False),
        ("M12 6v13", False),
        ("M9 19h6", False),
    ),
    "trash": (
        ("M3.5 6.5h17", False),
        ("M9 6.5V3.5h6v3", False),
        ("M6.15 8.65A2.16 2.16 0 0 1 8.16 6.5L15.84 6.5A2.16 2.16 0 0 1 17.85 8.65L17.15 18.85A2.16 2.16 0 0 1 14.84 21L9.16 21A2.16 2.16 0 0 1 6.85 18.85Z", False),
        ("M10 11v6M14 11v6", False),
    ),
    "upload": (
        ("M12 16.5V4", False),
        ("M7 9l5-5 5 5", False),
        ("M4 17.5v2A1.5 1.5 0 0 0 5.5 21h13a1.5 1.5 0 0 0 1.5-1.5v-2", False),
    ),
    "video": (
        ("M2.8 9.4A2.4 2.4 0 0 1 5.2 7L12.6 7A2.4 2.4 0 0 1 15 9.4L15 14.6A2.4 2.4 0 0 1 12.6 17L5.2 17A2.4 2.4 0 0 1 2.8 14.6Z", False),
        ("M15 11.2l6-3.2v8l-6-3.2z", False),
    ),
    "warning": (
        ("M10.95 4.89A2.16 2.16 0 0 1 13.05 4.89L20.55 18.31A2.16 2.16 0 0 1 19.44 20.2L4.56 20.2A2.16 2.16 0 0 1 3.45 18.31Z", False),
        ("M12 9.2v5", False),
        ("M12 17.2h.01", False),
    ),
    "window": (
        ("M5.4 4.5L18.6 4.5C19.9255 4.5 21 5.57452 21 6.9L21 17.1C21 18.4255 19.9255 19.5 18.6 19.5L5.4 19.5C4.07452 19.5 3 18.4255 3 17.1L3 6.9C3 5.57452 4.07452 4.5 5.4 4.5Z", False),
        ("M3 9h18", False),
    ),
}

#: 24 栅格边长（viewBox 0 0 24 24）。缩放比恒为「尺寸 / GRID」，不按墨迹外框算。
GRID = 24.0

#: 运行时未知键使用文件图标；自检必须单独检查键是否存在。
FALLBACK = "file"

def stroke_for(size: int) -> float:
    """渲染笔宽（24 栅格坐标）—— 规范 §三.2：等效物理笔宽 ≥1.05px。

    18px 是公式的交叉点（25.2 / 18 = 1.4）：18 及以上直接用素材原值 1.4，
    16 及以下按公式加粗（16→1.6、14→1.8、13→2.0）。
    这是全程序**唯一**算笔宽的地方，别处不许出现数字笔宽。
    """
    return max(1.4, 25.2 / max(1, int(size)))



def screen_dpr() -> float:
    """当前屏幕的缩放比（125%/150% 屏上返回 1.25/1.5）；无应用环境时退回 1。"""
    app = QGuiApplication.instance()
    if app is None:
        return 1.0
    scr = QGuiApplication.primaryScreen()
    return max(1.0, scr.devicePixelRatio()) if scr else 1.0


def pixmap(name: str, color: str = "#1B1B1B", px: int = 16,
           stroke: float | None = None, dpr: float | None = None) -> QPixmap:
    """渲染一枚图标位图（**整缩 24 栅格**，不按墨迹外框拉伸）。

    高分屏：按 dpr 渲染更大的物理位图再 setDevicePixelRatio 标记，
    Qt 1:1 落到物理像素，线条保持锐利。缩放比必须按**逻辑尺寸** px 算
    （= px / 24）—— 按物理尺寸算会把路径放大 dpr 倍后越界，
    150% 屏上勾号只剩右下角一小截（实测踩过）。

    stroke 是 24 栅格坐标里的笔宽；不给就按目标尺寸算（stroke_for）。
    """
    if dpr is None:
        dpr = screen_dpr()
    dpr = max(1.0, float(dpr))
    real = max(1, round(px * dpr))

    parts = TABLE.get(name)
    if parts is None:
        if os.environ.get("CLIPSYNC_STRICT_ICONS") == "1":
            raise KeyError(f"未知图标键: {name}")
        logging.getLogger(__name__).error("未知图标键: %s，使用文件图标", name)
        parts = TABLE[FALLBACK]
    if stroke is None:
        stroke = stroke_for(px)

    pm = QPixmap(real, real)
    pm.setDevicePixelRatio(dpr)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.scale(px / GRID, px / GRID)

    brush = QColor(color)
    pen = QPen(brush)
    pen.setWidthF(stroke)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)

    for d, filled in parts:
        pp = _parse(d)
        if filled:
            # 实心块只填不描：描边会让边缘多一圈，圆点看起来比同伴大一号
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(brush)
        else:
            p.setPen(pen)
            p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(pp)
    p.end()
    return pm


def _parse(d: str) -> QPainterPath:
    """极简 SVG 路径解析：M/L/H/V（含相对）+ A（圆弧）+ C/S（三次贝塞尔）。

    圆弧必须真画成弧线：早期版本把 a 当成直线连过去，圆形图标全变成三角/斜杠，
    看着就是"图标错乱"。这里按 SVG 的 endpoint→center 参数化算出圆心与角度，
    再采样成折线（描边宽度才均匀）。
    token 必须严格消费前移，否则遇到不认识的字母会空转。
    """
    import math

    pp = QPainterPath()
    cur = [0.0, 0.0]
    start = [0.0, 0.0]
    last_ctrl = None                     # S/s 用：上一次的贝塞尔控制点
    tokens = re.findall(r"[MmLlHhVvAaCcSsQqTtZz]|-?\d*\.?\d+", d.replace(",", " "))
    i = 0
    cmd = ""
    n = len(tokens)
    guard = 0

    def num(k):
        try:
            return float(tokens[k])
        except (IndexError, ValueError):
            return 0.0

    def arc_to(x1, y1, rx, ry, phi_deg, large, sweep, x2, y2):
        """SVG 圆弧 → 折线采样。"""
        if rx == 0 or ry == 0 or (abs(x1 - x2) < 1e-9 and abs(y1 - y2) < 1e-9):
            pp.lineTo(x2, y2)
            return
        rx, ry = abs(rx), abs(ry)
        phi = math.radians(phi_deg)
        cosp, sinp = math.cos(phi), math.sin(phi)

        dx2, dy2 = (x1 - x2) / 2.0, (y1 - y2) / 2.0
        x1p = cosp * dx2 + sinp * dy2
        y1p = -sinp * dx2 + cosp * dy2

        lam = (x1p * x1p) / (rx * rx) + (y1p * y1p) / (ry * ry)
        if lam > 1:
            scale = math.sqrt(lam)
            rx *= scale
            ry *= scale

        num_ = rx * rx * ry * ry - rx * rx * y1p * y1p - ry * ry * x1p * x1p
        den = rx * rx * y1p * y1p + ry * ry * x1p * x1p
        coef = math.sqrt(max(0.0, num_ / den)) if den else 0.0
        if large == sweep:
            coef = -coef
        cxp = coef * rx * y1p / ry
        cyp = -coef * ry * x1p / rx

        cx = cosp * cxp - sinp * cyp + (x1 + x2) / 2.0
        cy = sinp * cxp + cosp * cyp + (y1 + y2) / 2.0

        def ang(ux, uy, vx, vy):
            dot = ux * vx + uy * vy
            norm = math.hypot(ux, uy) * math.hypot(vx, vy)
            a = math.acos(max(-1.0, min(1.0, dot / norm))) if norm else 0.0
            if ux * vy - uy * vx < 0:
                a = -a
            return a

        theta1 = ang(1, 0, (x1p - cxp) / rx, (y1p - cyp) / ry)
        dtheta = ang((x1p - cxp) / rx, (y1p - cyp) / ry,
                     (-x1p - cxp) / rx, (-y1p - cyp) / ry)
        if not sweep and dtheta > 0:
            dtheta -= 2 * math.pi
        elif sweep and dtheta > 0 and dtheta < 2 * math.pi:
            pass
        elif sweep and dtheta < 0:
            dtheta += 2 * math.pi

        steps = max(6, int(abs(dtheta) / (math.pi / 12)))
        for k in range(1, steps + 1):
            th = theta1 + dtheta * k / steps
            px = cx + rx * math.cos(th) * cosp - ry * math.sin(th) * sinp
            py = cy + rx * math.cos(th) * sinp + ry * math.sin(th) * cosp
            pp.lineTo(px, py)

    def cubic(c1, c2, end, steps=16):
        x0, y0 = cur
        for k in range(1, steps + 1):
            t = k / steps
            mt = 1 - t
            px = (mt ** 3 * x0 + 3 * mt * mt * t * c1[0]
                  + 3 * mt * t * t * c2[0] + t ** 3 * end[0])
            py = (mt ** 3 * y0 + 3 * mt * mt * t * c1[1]
                  + 3 * mt * t * t * c2[1] + t ** 3 * end[1])
            pp.lineTo(px, py)

    while i < n and guard < 20000:
        guard += 1
        t = tokens[i]
        if t.isalpha():
            cmd = t
            i += 1
            if cmd in ("z", "Z"):
                pp.closeSubpath()
                cur = list(start)
                last_ctrl = None
            continue

        if cmd in ("M", "m", "L", "l"):
            x, y = num(i), num(i + 1)
            if cmd.islower():
                x, y = cur[0] + x, cur[1] + y
            if cmd in ("M", "m"):
                pp.moveTo(x, y)
                start = [x, y]
                cmd = "l" if cmd == "m" else "L"      # 后续坐标按 LineTo 处理
            else:
                pp.lineTo(x, y)
            cur = [x, y]
            last_ctrl = None
            i += 2
        elif cmd in ("H", "h"):
            x = num(i)
            x = cur[0] + x if cmd == "h" else x
            pp.lineTo(x, cur[1])
            cur[0] = x
            last_ctrl = None
            i += 1
        elif cmd in ("V", "v"):
            y = num(i)
            y = cur[1] + y if cmd == "v" else y
            pp.lineTo(cur[0], y)
            cur[1] = y
            last_ctrl = None
            i += 1
        elif cmd in ("A", "a"):
            if i + 6 >= n:
                break
            rx, ry, rot = num(i), num(i + 1), num(i + 2)
            large, sweep = int(num(i + 3)), int(num(i + 4))
            x, y = num(i + 5), num(i + 6)
            if cmd == "a":
                x, y = cur[0] + x, cur[1] + y
            arc_to(cur[0], cur[1], rx, ry, rot, large, sweep, x, y)
            cur = [x, y]
            last_ctrl = None
            i += 7
        elif cmd in ("C", "c"):
            if i + 5 >= n:
                break
            c1 = [num(i), num(i + 1)]
            c2 = [num(i + 2), num(i + 3)]
            end = [num(i + 4), num(i + 5)]
            if cmd == "c":
                c1 = [cur[0] + c1[0], cur[1] + c1[1]]
                c2 = [cur[0] + c2[0], cur[1] + c2[1]]
                end = [cur[0] + end[0], cur[1] + end[1]]
            cubic(c1, c2, end)
            last_ctrl = c2
            cur = end
            i += 6
        elif cmd in ("S", "s"):
            if i + 3 >= n:
                break
            c2 = [num(i), num(i + 1)]
            end = [num(i + 2), num(i + 3)]
            if cmd == "s":
                c2 = [cur[0] + c2[0], cur[1] + c2[1]]
                end = [cur[0] + end[0], cur[1] + end[1]]
            if last_ctrl is None:
                c1 = list(cur)
            else:
                c1 = [2 * cur[0] - last_ctrl[0], 2 * cur[1] - last_ctrl[1]]
            cubic(c1, c2, end)
            last_ctrl = c2
            cur = end
            i += 4
        else:
            # 未知命令：跳过这个数字，继续往后找
            i += 1
    return pp


def icon(name: str, color: str = "#1B1B1B", px: int = 16,
         stroke: float | None = None) -> QIcon:
    """QIcon：2x 超采样、**不标 DPR**，交给引擎按目标尺寸平滑缩小。

    实测（150% 真机）：给 QIcon 塞多档带 DPR 标记的位图，QMenu 这类原生弹出层
    会按物理像素原样画出来 → 图标偏大且被裁切。一张 2x 大图在任何绘制路径下
    尺寸都正确，缩小渲染也依然锐利。

    笔宽按**目标尺寸**算（不是 2x 渲染尺寸）：2x 只是超采样，
    缩小一半后等效笔宽正好回到 stroke_for(px) 那一档。
    """
    return QIcon(pixmap(name, color, px * 2,
                        stroke_for(px) if stroke is None else stroke, dpr=1.0))


def pixmap_hi(name: str, color: str = "#1B1B1B", px: int = 16,
              stroke: float | None = None) -> QPixmap:
    """定宽 QLabel 用的图标位图：2x 物理像素、不标 DPR。

    配合消费方的 setFixedSize(px) + setScaledContents(True) 使用。
    带 DPR 标记的位图在真机上会被定宽 QLabel 按设备像素原样画出来
    （13px 的槽只画出位图左上 65%，关于框的邮件图标实测踩过）。
    """
    return pixmap(name, color, px * 2,
                  stroke_for(px) if stroke is None else stroke, dpr=1.0)


def blank(px: int = 16) -> QIcon:
    """透明占位图标。

    用途：菜单里可勾选项「没勾上时图标列留空」（规范 §五.1），
    但列宽必须固定，否则全不勾时文字会整体左移。
    用一张透明图占位，列宽不变、视觉上仍是空的。
    """
    pm = QPixmap(2 * px, 2 * px)
    pm.fill(Qt.GlobalColor.transparent)
    return QIcon(pm)


def app_icon() -> QIcon:
    """程序图标（标题栏 / 托盘 / 关于框标题栏用）。

    ico 优先（内含 16/24/32/48/64/128/256 七帧，系统按需取帧，不缩放）；
    个别环境读不出 ico 时退到 256 的 PNG，都没有才返回空图标。
    """
    from clipsync_win import paths

    for name in ("clipsync.ico", "clipsync-256.png"):
        path = paths.resource_path("resources", name)
        if path:
            ic = QIcon(path)
            if not ic.isNull():
                return ic
    return QIcon()
