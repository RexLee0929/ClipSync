"""程序提示条（规范 §七.5「静音清单」）。

样式对齐 OAIRouter 的 `Toast.xaml`（同一个模子，两个程序看起来是一家人）：

    ┌────────────────────────────────┐
    │ ✓  已上传：文本 · 148 字节      │   ← 白卡 · 圆角 10 · 1px 淡色边
    └────────────────────────────────┘      左侧 16px 线性图标 + 12px 正文

**两种落点，按主窗口在不在决定**：

* 主窗口看得见 → **窗口内的浮层**，贴在程序中上方（y=56）。
  它是主窗口的子控件，盖不住别的应用，窗口一动它跟着动。
* 主窗口藏起来了（最小化到托盘）→ **屏幕右下角的小弹窗**（置顶、无焦点、不进通知中心）。
  这时候没有「程序里」可贴，只能退到任务栏一侧 —— 「已最小化到托盘」这句就走这条路。

为什么不用托盘气泡 / 系统 Toast：
    `QSystemTrayIcon.showMessage()` 走的是系统通知，是否响铃由用户的
    「通知」设置决定 —— 程序管不了。规范也明确把 `NotifyIcon.ShowBalloonTip`
    列入禁用清单。

三种语气（图标 + 颜色）：
    info  圆点 i  —— 中性提示（已打开目录、已复制、已最小化到托盘）
    ok    强调色勾 —— 真的完成了（已上传、密码已修改）
    warn  警告三角 —— 出错了
"""

from __future__ import annotations

import time
from typing import Optional

from PyQt6.QtCore import QPoint, QPropertyAnimation, QRect, QRectF, Qt, QTimer
from PyQt6.QtGui import (
    QColor, QFont, QFontMetrics, QGuiApplication, QPainter, QPen, QTextLayout, QTextOption,
)
from PyQt6.QtWidgets import QApplication, QGraphicsOpacityEffect, QWidget

from clipsync_win import icons
from clipsync_win.theme import INK, SURFACE, WARN, Theme

MARGIN = 8           # 角落弹窗距工作区边缘
MIN_W = 230          # 卡片最小宽度
MAX_W = 370          # 卡片最大宽度
PAD_X, PAD_Y = 14, 11
GLYPH = 16           # 左侧图标尺寸
GAP = 9              # 图标 → 文字
LINE_H = 18          # 正文行高
LIFE_MS = 3200       # 自动消失
FADE_MS = 120        # 淡入时长
RADIUS = 10

#: 窗口内浮层距顶部（菜单栏约 28，再留一点呼吸）
TOP_INSIDE = 56
#: 对话框里距底部（压在上面会盖住正文和按钮）
BOTTOM_INSIDE = 56

#: 三种语气 → (图标名, 颜色)
LEVELS = {
    "info": ("info", None),          # 颜色取强调色
    "ok": ("success", None),         # 规范 §七：完成类用 success，不再画裸勾
    "warn": ("warning", WARN),
}

#: 限频（照 OAIRouter：同一条 20 秒内不重复，任意两条至少隔 2 秒）
DEDUPE_S = 20.0
GAP_S = 2.0


def border_color() -> str:
    """卡片边框：品牌色相的低饱和淡色（OAIRouter 用 #DEE6F0，同一个观感）。"""
    return Theme.hue_offset(0.0, sat=0.22, light=0.90)


class _Card(QWidget):
    """卡片本体：白底圆角 + 左侧图标 + 自动折行的正文（两种落点共用）。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._text = ""
        self._level = "info"
        self._text_w = MAX_W - 2 * PAD_X - GLYPH - GAP
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.hide()

        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._dismiss)

    # ------------------------------------------------------------------ 内容
    def _lines(self, font: QFont, width: int) -> list:
        """按 Qt 自己的断行规则切行（CJK 逐字可断、拉丁按词断，超长 token 才硬切）。"""
        if not self._text:
            return []
        layout = QTextLayout(self._text, font)
        option = QTextOption()
        option.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        layout.setTextOption(option)
        layout.beginLayout()
        out = []
        while len(out) < 4:
            line = layout.createLine()
            if not line.isValid():
                break
            line.setLineWidth(width)
            out.append(self._text[line.textStart():line.textStart() + line.textLength()].rstrip())
        layout.endLayout()
        return out

    def set_text(self, text: str, level: str = "info"):
        """按文字算出卡片尺寸（宽 230~370，高度随行数长）。"""
        self._text = (text or "").replace("\r", "")
        self._level = level if level in LEVELS else "info"

        font = QFont(self.font())
        font.setPixelSize(12)
        fm = QFontMetrics(font)
        max_text_w = MAX_W - 2 * PAD_X - GLYPH - GAP
        lines = self._lines(font, max_text_w)
        natural = max((fm.horizontalAdvance(ln) for ln in lines), default=0)
        self._text_w = max(60, min(max_text_w, natural))
        w = max(MIN_W, min(MAX_W, 2 * PAD_X + GLYPH + GAP + self._text_w))
        h = 2 * PAD_Y + max(GLYPH + 1, max(1, len(lines)) * LINE_H)
        self.setFixedSize(w, h)
        self.update()

    # ------------------------------------------------------------------ 绘制
    def paintEvent(self, event):                     # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)

        # 只画圆角卡：卡片之外不画 —— 浮层时露出父窗口内容，独立窗时保持透明
        card = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        p.setPen(QPen(QColor(border_color()), 1))
        p.setBrush(QColor(SURFACE))
        p.drawRoundedRect(card, RADIUS, RADIUS)

        glyph_name, glyph_color = LEVELS[self._level]
        color = glyph_color or Theme.accent
        pm = icons.pixmap(glyph_name, color, GLYPH)
        p.drawPixmap(PAD_X, PAD_Y + 1, pm)

        font = QFont(self.font())
        font.setPixelSize(12)
        p.setFont(font)
        p.setPen(QPen(QColor(INK)))
        x = PAD_X + GLYPH + GAP
        y = PAD_Y
        for line in self._lines(font, MAX_W - 2 * PAD_X - GLYPH - GAP):
            p.drawText(QRect(x, y, self._text_w, LINE_H),
                       int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter), line)
            y += LINE_H
        p.end()

    def mousePressEvent(self, event):                # noqa: N802
        self._dismiss()

    def _dismiss(self):
        self._timer.stop()
        self.hide()


class Toast(_Card):
    """主窗口里的浮层提示：贴窗口中上方，盖不住别的程序。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        # 子控件：不画背景、不抢焦点（卡片之外露出父窗口内容，圆角自然）
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setAutoFillBackground(False)
        self._effect = QGraphicsOpacityEffect(self)
        self._effect.setOpacity(1.0)
        self.setGraphicsEffect(self._effect)
        self._fade = QPropertyAnimation(self._effect, b"opacity", self)
        self._fade.setDuration(FADE_MS)
        self._fade.setStartValue(0.0)
        self._fade.setEndValue(1.0)

    def place(self, owner: QWidget):
        x = max(0, (owner.width() - self.width()) // 2)
        if _is_main_window(owner):
            y = TOP_INSIDE
        else:
            y = max(TOP_INSIDE, owner.height() - self.height() - BOTTOM_INSIDE)
        self.move(QPoint(x, y))

    def flash(self, text: str, level: str, owner: QWidget):
        self.set_text(text, level)
        if self.parent() is not owner:
            self.setParent(owner)
        self.place(owner)
        self.raise_()
        self.show()
        try:
            self._fade.stop()
            self._fade.start()
        except Exception:
            self._effect.setOpacity(1.0)
        self._timer.start(LIFE_MS)


class CornerToast(_Card):
    """屏幕右下角的小弹窗：主窗口藏起来（最小化到托盘）时才用。"""

    def __init__(self):
        super().__init__(None)
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.WindowDoesNotAcceptFocus
            # 关掉系统投影：透明窗 + 系统投影在 Windows 上会把四角合成黑的
            | Qt.WindowType.NoDropShadowWindowHint
        )
        # 圆角靠逐像素 alpha（setMask 在 150% 屏上会被切成台阶）
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self._fade = QPropertyAnimation(self, b"windowOpacity", self)
        self._fade.setDuration(FADE_MS)
        self._fade.setStartValue(0.0)
        self._fade.setEndValue(1.0)

    def flash(self, text: str, level: str):
        self.set_text(text, level)
        screen = QGuiApplication.primaryScreen()
        if screen is not None:
            area = screen.availableGeometry()
            self.move(QPoint(area.right() - self.width() - MARGIN + 1,
                             area.bottom() - self.height() - MARGIN + 1))
        self.setWindowOpacity(0.0)
        self.show()
        self.raise_()
        try:
            self._fade.stop()
            self._fade.start()
        except Exception:
            self.setWindowOpacity(1.0)
        self._timer.start(LIFE_MS)


_OVERLAY: Optional[Toast] = None
_CORNER: Optional[CornerToast] = None
_last_text = ""
_last_at = 0.0


def _is_main_window(widget) -> bool:
    return widget is not None and widget.metaObject().className() == "HistoryWindow"


def _main_window():
    """当前的主窗口（没有就退回活动窗口）。"""
    app = QApplication.instance()
    if app is None:
        return None
    for w in app.topLevelWidgets():
        if _is_main_window(w) and w.isVisible():
            return w
    return app.activeWindow()


def show(text: str, level: str = "info", owner: Optional[QWidget] = None, force: bool = False):
    """提示入口（同一时刻只保留一条；限频去重照 OAIRouter）。

    owner 可见 → 它里面的浮层；owner 不可见 → 屏幕右下角小弹窗。
    """
    global _OVERLAY, _CORNER, _last_text, _last_at

    if not text:
        return
    app = QApplication.instance()
    if app is None:
        return

    now = time.monotonic()
    if not force:
        if text == _last_text and (now - _last_at) < DEDUPE_S:
            return
        if (now - _last_at) < GAP_S:
            return
    _last_text, _last_at = text, now

    target = owner or _main_window()
    if target is not None and target.isVisible():
        if _OVERLAY is None:
            _OVERLAY = Toast(target)
        _OVERLAY.flash(text, level, target)
        if _CORNER is not None:
            _CORNER._dismiss()
        return

    # 主窗口看不见（最小化到托盘）：退到任务栏一侧
    if _CORNER is None:
        _CORNER = CornerToast()
    _CORNER.flash(text, level)
