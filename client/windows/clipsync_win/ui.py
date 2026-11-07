"""PC 客户端界面（遵循《程序本体设计规范》）。

主窗口四段式：标题栏（DWM 定制）+ 菜单栏（数据驱动）+ 内容区（一屏，不出现页面级滚动）
+ 状态栏（26px，只放运行时状态）。配色由程序图标派生（theme.py），代码里不写品牌色。
"""

from __future__ import annotations

import base64
import copy
import html
import re
import sys
import time
from typing import Dict, List, Optional

from PyQt6.QtCore import QEvent, QItemSelectionModel, QPoint, QRect, QRectF, QSize, Qt, QTimer
from PyQt6.QtGui import QColor, QFont, QIcon, QPainter, QPainterPath, QPen, QPixmap, QTextOption
from PyQt6.QtWidgets import (
    QAbstractItemView, QApplication, QButtonGroup, QCheckBox, QComboBox, QDialog,
    QDialogButtonBox, QFileDialog,
    QFormLayout, QFrame, QGridLayout, QGroupBox, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QListWidget,
    QListWidgetItem, QMainWindow, QMenu, QPushButton, QSizePolicy, QSpinBox, QStatusBar, QStyle,
    QStyledItemDelegate, QStyleOptionViewItem, QTableWidget, QTableWidgetItem, QTabWidget,
    QScrollArea, QTextBrowser, QTextEdit, QVBoxLayout, QWidget,
)

from clipsync_core.framing import KIND_FILE, KIND_IMAGE, KIND_TEXT, KIND_VIDEO, Preview, display_kind
from clipsync_win import dialog, icons, menu
from clipsync_win.menu_builder import Menu, MenuBuilder
from clipsync_win.theme import BODY, INK, LINE, Theme
from clipsync_win.version import APP_NAME, version_string

KIND_LABEL = {KIND_TEXT: "文本", KIND_IMAGE: "图片", KIND_VIDEO: "视频", KIND_FILE: "文件"}

#: 内容预览列里挂缩略图的自定义 role（显示文字仍走 DisplayRole）
THUMB_ROLE = Qt.ItemDataRole.UserRole + 1

#: 单元格内容的对齐方式（左 / 中 / 右），由标题栏的三个切换按钮统一设置。
#: PreviewDelegate 自绘缩略图时也要读它，否则图片行不会跟着切。
ALIGN_ROLE = Qt.ItemDataRole.UserRole + 2

#: 文本预览最多露出的字数 / 最多画几个遮罩点
MASK_KEEP = 6
MASK_MAX_DOTS = 18


def make_icon(kind: Optional[int] = None, size: int = 32) -> QIcon:
    """托盘 / 列表用的小色块图标（菜单与关于框走 icons 的线性路径）。

    类型色不写死：从图标派生的种子色相 ±1/3 圆周取（规范 §三，
    之前写死 #10b981/#f59e0b/#64748b 绕过了派生）。

    图形一律走 icons 的 24 viewBox 线性路径，**不在色块里写字符**：
    早期用 T / ▣ / F 当字形，其中 ▣(U+25A3) 在 Microsoft YaHei UI 里没有字形，
    真机上直接显示成豆腐块（截图实测），与「不用字体图标」的规范也冲突。

    按 2 倍物理像素绘制、不标 DPR：QIcon 交给引擎按目标尺寸平滑缩小，
    150% 屏上不会因为拿 32px 位图去凑 48 物理像素而发虚。
    """
    scale = 2
    pm = QPixmap(size * scale, size * scale)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.scale(scale, scale)
    color = {KIND_TEXT: Theme.accent, KIND_IMAGE: Theme.hue_offset(1 / 3),
             KIND_FILE: Theme.hue_offset(-1 / 3)}.get(kind, Theme.hue_offset(0.5, sat=0.10))
    p.setBrush(QColor(color))
    p.setPen(Qt.PenStyle.NoPen)
    p.drawRoundedRect(2, 2, size - 4, size - 4, 6, 6)

    glyph_name = {KIND_TEXT: "text", KIND_IMAGE: "image", KIND_FILE: "file"}.get(kind, "list")
    glyph_px = max(8, round(size * 0.58))
    glyph = icons.pixmap(glyph_name, "#FFFFFF", glyph_px, dpr=1.0)
    p.drawPixmap(int((size - glyph_px) / 2), int((size - glyph_px) / 2), glyph)
    p.end()
    return QIcon(pm)


def human_size(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024.0
    return f"{n:.1f} GB"


def human_size_short(n: int) -> str:
    """配额那种「看个大概」的场合：整数就不带 .0（412.0 KB → 412 KB）。"""
    return human_size(n).replace(".0 ", " ")


def human_remain(seconds: int) -> str:
    if seconds <= 0:
        return "已过期"
    m, s = divmod(int(seconds), 60)
    h, m = divmod(m, 60)
    d, h = divmod(h, 24)
    if d:
        return f"{d}天{h}小时"
    if h:
        return f"{h}小时{m}分"
    if m:
        return f"{m}分{s}秒"
    return f"{s}秒"


def fmt_time(ts: int) -> str:
    return time.strftime("%m-%d %H:%M:%S", time.localtime(ts))


def fmt_latency(ms: Optional[float]) -> str:
    """延迟的文字形式（只给数字和单位，前缀「延迟」由调用方拼）。"""
    if ms is None:
        return ""
    if ms < 1:
        return "<1 ms"
    if ms < 1000:
        return f"{ms:.0f} ms"
    return f"{ms / 1000:.1f} s"


def mask_text(snippet: str, keep: int = MASK_KEEP) -> str:
    """把文本预览遮掉一部分再显示。

    历史列表常常是「别人也能看到你屏幕」的场合（会议室、共享屏），把整段文本
    摊在列表里等于明文外泄。规则：最多露出前 keep 个字；本身就很短的文本
    （验证码、密码之类）只露 1 个字；其余用 ● 代替，遮住的长度封顶
    MASK_MAX_DOTS（长文本不至于把整行铺满圆点）。换行显示成 ⏎ 保持单行。
    """
    s = (snippet or "").strip()
    if not s:
        return ""
    s = s.replace("\r\n", "\n").replace("\r", "\n").replace("\n", " ⏎ ")
    if len(s) <= keep:
        shown = max(1, len(s) // 3)          # 短文本：只露开头一点点
    else:
        shown = keep
    hidden = len(s) - shown
    dots = min(hidden, MASK_MAX_DOTS)
    return s[:shown] + "●" * dots + ("…" if hidden > dots else "")


def thumb_pixmap(pv: Optional[Preview]) -> Optional[QPixmap]:
    """预览里的缩略图（服务端存的是密文，这里已经解密成 base64 JPEG）。"""
    if pv is None or not pv.thumb_b64:
        return None
    try:
        pm = QPixmap()
        if pm.loadFromData(base64.b64decode(pv.thumb_b64)) and not pm.isNull():
            return pm
    except Exception:
        pass
    return None


def preview_cell(pv: Optional[Preview], kind: int, mask: bool):
    """内容预览列要的三样东西：显示文字、悬停提示、缩略图（没有就是 None）。"""
    if pv is None:
        return "(无预览)", "", None
    name = (pv.name or "").strip()
    if kind == KIND_TEXT:
        text = (pv.snippet or "").strip()
        if not text:
            return "(空文本)", "", None
        if mask:
            return mask_text(text), "文本预览已遮罩：双击内容可查看全文", None
        shown = text.replace("\r\n", "\n").replace("\r", "\n").replace("\n", " ⏎ ")
        return shown, text, None
    if kind == KIND_IMAGE:
        size = f"{pv.width}×{pv.height}" if pv.width and pv.height else ""
        thumb = thumb_pixmap(pv)
        tip = " · ".join(x for x in (name, size) if x)
        if thumb is not None:
            return (size or name or "图片"), tip, thumb
        # 没缩略图（上传时关掉了缩略图 / 老数据）：把尺寸和原因都写清楚
        return " · ".join(x for x in (size, f"{name or '图片'}（无缩略图，双击查看图片）") if x), tip, None
    return (name or "(未命名)"), name, None


class PreviewDelegate(QStyledItemDelegate):
    """内容预览列：图片条目直接把缩略图画出来，文本 / 文件照常画字。

    默认的 QTableWidgetItem 只能挂图标，而图标尺寸是整表统一的（16~20px）——
    缩略图挤在那么小的槽里等于看不见，用户看到的就是「图片内容无法正常预览」。
    这里自己画：左侧缩略图（等比缩放、圆角裁切、细边框），右侧尺寸说明。
    """

    THUMB_W = 72
    THUMB_H = 32
    PAD = 4

    def paint(self, painter, option, index):        # noqa: N802 - Qt 命名
        pm = index.data(THUMB_ROLE)
        if not isinstance(pm, QPixmap) or pm.isNull():
            super().paint(painter, option, index)
            return

        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        opt.text = ""                                # 文字自己画，位置跟着缩略图走
        widget = opt.widget
        style = widget.style() if widget is not None else QApplication.style()
        style.drawControl(QStyle.ControlElement.CE_ItemViewItem, opt, painter, widget)

        rect = option.rect
        text = str(index.data(Qt.ItemDataRole.DisplayRole) or "")
        fm = painter.fontMetrics()
        # 框高按行内可用空间收一下：行高还没生效时 rect 只有 38，
        # 固定 36 以上就会顶破行的上下边界（用户截图里竖图压到了分隔线）
        thumb_h = max(18, min(self.THUMB_H, rect.height() - 10))
        ratio = pm.width() / max(1, pm.height())
        bw = max(22, min(self.THUMB_W, round(thumb_h * ratio)))
        # 整组（缩略图 + 间距 + 说明文字）在列里居中：先量出文字宽度，
        # 再倒推左边距，而不是固定贴左
        max_text_w = max(0, rect.width() - bw - 8 - 2 * self.PAD)
        text_w = min(fm.horizontalAdvance(text), max_text_w) if text else 0
        total = bw + (8 + text_w if text_w else 0)
        # 跟着标题栏的对齐开关走：靠左贴边、居中、靠右贴边
        raw = index.data(ALIGN_ROLE)
        align = int(raw) if isinstance(raw, int) else Qt.AlignmentFlag.AlignCenter.value
        if align == Qt.AlignmentFlag.AlignLeft.value:
            x0 = rect.left() + self.PAD
        elif align == Qt.AlignmentFlag.AlignRight.value:
            x0 = rect.right() - total - self.PAD + 1
        else:
            x0 = rect.left() + max(self.PAD, (rect.width() - total) // 2)
        box = QRect(x0, rect.top() + max(0, (rect.height() - thumb_h) // 2),
                    bw, thumb_h)

        painter.save()
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        clip = QPainterPath()
        clip.addRoundedRect(QRectF(box), 3, 3)
        painter.setClipPath(clip)
        # 再和单元格求交：不管上面算出的框多大，都不会画到相邻行 / 分隔线上
        painter.setClipRect(option.rect, Qt.ClipOperation.IntersectClip)
        # 在自适应宽度的框里等比铺满：裁切量只剩边角几个像素，内容基本完整
        scaled = pm.scaled(bw, thumb_h,
                           Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                           Qt.TransformationMode.SmoothTransformation)
        sx = max(0, (scaled.width() - bw) // 2)
        sy = max(0, (scaled.height() - thumb_h) // 2)
        painter.drawPixmap(box, scaled, QRect(sx, sy, bw, thumb_h))
        painter.restore()

        painter.save()
        painter.setPen(QPen(QColor(LINE)))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRoundedRect(QRectF(box).adjusted(0.5, 0.5, -0.5, -0.5), 3, 3)
        painter.restore()

        text = str(index.data(Qt.ItemDataRole.DisplayRole) or "")
        if text and text_w:
            area = QRect(box.right() + 8, rect.top(), text_w, rect.height())
            painter.save()
            painter.setPen(QColor(BODY))
            # 宽度够就原样画：elidedText 的阈值正好等于文本宽度时，
            # Qt 会因为取整认为「差一点放不下」，给「748×1088」补上省略号，
            # 明明右边还有大片空白却显示成「748×10…」
            need = fm.horizontalAdvance(text)
            shown = text if need <= text_w else fm.elidedText(
                text, Qt.TextElideMode.ElideRight, text_w)
            painter.drawText(area, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                             shown)
            painter.restore()


class PreviewOverlay(QWidget):
    """双击「内容预览」弹出的浮层：文本看全文、图片看大图。

    覆盖整个主窗口（半透明压暗）；点卡片以外的地方或按 Esc 关闭 —— 点图片本身不关闭，
    想细看哪块就点哪块。

    图片要的是**原图**，所以由控制器按需下载（列表里只有 60px 缩略图）。
    """

    def __init__(self, parent):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self._mode = "text"
        self._pix: Optional[QPixmap] = None

        self._card = QFrame(self)
        self._card.setObjectName("previewCard")
        self._card.setStyleSheet(
            "#previewCard { background: #FFFFFF; border: 1px solid %s; border-radius: 10px; }" % LINE)
        lay = QVBoxLayout(self._card)
        lay.setContentsMargins(12, 12, 12, 8)
        lay.setSpacing(8)

        self._img = QLabel()
        self._img.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._img.setStyleSheet("background: transparent;")
        self._txt = QTextBrowser()
        self._txt.setFrameShape(QFrame.Shape.NoFrame)
        self._txt.setStyleSheet("QTextBrowser { background: transparent; border: none; }")
        self._hint = QLabel("")
        self._hint.setProperty("role", "hint")
        self._hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(self._img, 1)
        lay.addWidget(self._txt, 1)
        lay.addWidget(self._hint)
        self._card.installEventFilter(self)
        self._img.installEventFilter(self)
        self.hide()

    # ------------------------------------------------------------------ 对外
    def show_loading(self, text: str = "正在取回…"):
        self._mode = "text"
        self._pix = None
        self._txt.setPlainText(text)
        self._present()

    def show_text(self, text: str):
        self._mode = "text"
        self._pix = None
        self._txt.setPlainText(text)
        self._present()

    def show_image(self, pm: QPixmap):
        self._mode = "image"
        self._pix = pm
        self._present()

    def close_overlay(self):
        self.hide()
        self._img.clear()
        self._txt.clear()
        self._pix = None

    # ------------------------------------------------------------------ 内部
    def _present(self):
        # 先完成内容、尺寸和位置，再显示，避免第一帧露出旧卡片或默认布局。
        self.setUpdatesEnabled(False)
        try:
            parent = self.parentWidget()
            if parent is not None:
                self.setGeometry(parent.rect())
            self._layout_card()
        finally:
            self.setUpdatesEnabled(True)
        self.show()
        self.raise_()
        self.setFocus()

    def _center_text(self):
        """正文水平居中。

        卡片高度本来就是贴着内容算的（见 _layout_card），垂直方向不用再调；
        这里只把段落对齐改成居中，短文本不会挤在左上角。
        """
        doc = self._txt.document()
        opt = doc.defaultTextOption()
        opt.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        doc.setDefaultTextOption(opt)

    def _layout_card(self):
        w, h = self.width(), self.height()
        if self._mode == "image" and self._pix is not None:
            # 只缩不放：小图按原始像素显示。放大会糊，糊掉的「大图」比小图更难看清
            scaled = self._pix.scaled(min(max(200, int(w * 0.80)), self._pix.width()),
                                      min(max(160, int(h * 0.70)), self._pix.height()),
                                      Qt.AspectRatioMode.KeepAspectRatio,
                                      Qt.TransformationMode.SmoothTransformation)
            self._img.setPixmap(scaled)
            self._img.setFixedSize(scaled.size())
            self._img.show()
            self._txt.hide()
            content = scaled
            self._hint.setText(f"{self._pix.width()}×{self._pix.height()}　·　"
                               "单击图片以外的地方或按 Esc 关闭")
        else:
            # 短正文别撑成半屏：宽度固定一个读着舒服的值，高度跟着内容走（有上限）
            tw = max(300, min(640, w - 120))
            self._center_text()
            doc = self._txt.document()
            doc.setTextWidth(max(120, tw - 12))
            need = int(doc.size().height()) + 6
            th = max(96, min(int(h * 0.72), need))
            self._txt.setFixedSize(tw, th)
            # 内容比视口矮时，用上边距把它压到垂直中间（水平居中由 _center_text 管）；
            # 长文本会滚动，pad 归零，仍然从顶部开始
            self._txt.setViewportMargins(0, max(0, (th - need) // 2), 0, 0)
            self._txt.show()
            self._img.hide()
            content = QSize(tw, th)
            self._hint.setText("单击卡片以外的地方或按 Esc 关闭")

        # 卡片尺寸自己算：setFixedSize 之后 adjustSize 不会再变（会一直沿用第一次的大小）
        hint_h = self._hint.sizeHint().height()
        cw = min(content.width() + 24 + 2, w - 40)
        ch = min(content.height() + hint_h + 8 + 12 + 8 + 2, h - 40)
        self._card.setFixedSize(cw, ch)
        self._card.move((w - cw) // 2, (h - ch) // 2)

    def eventFilter(self, obj, event):               # noqa: N802 - Qt 命名
        # 点图片本身不关（要对着细节看）；正文交给 QTextBrowser 自己处理，好选字
        if obj is self._img and event.type() == QEvent.Type.MouseButtonPress:
            return True
        # 点卡片的白边（不是图片、也不是正文）也算「图片以外」，一样关掉
        if obj is self._card and event.type() == QEvent.Type.MouseButtonPress:
            self.close_overlay()
            return True
        return super().eventFilter(obj, event)

    def paintEvent(self, event):                     # noqa: N802 - Qt 命名
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(0, 0, 0, 140))

    def mousePressEvent(self, event):                # noqa: N802 - Qt 命名
        self.close_overlay()

    def keyPressEvent(self, event):                  # noqa: N802 - Qt 命名
        if event.key() == Qt.Key.Key_Escape:
            self.close_overlay()
            return
        super().keyPressEvent(event)

    def resizeEvent(self, event):                    # noqa: N802 - Qt 命名
        super().resizeEvent(event)
        if self.isVisible():
            self._layout_card()


def normalize_server_url(text: str) -> str:
    """保留地址原文，仅去除首尾空白。"""
    url = (text or "").strip()
    return url.rstrip("/") if "://" in url and url.partition("://")[2].strip("/") else url


def valid_server_url(text: str) -> bool:
    from urllib.parse import urlsplit
    try:
        u = urlsplit(text)
        return (u.scheme in ("http", "https") and bool(u.hostname) and u.port != 0
                and not u.username and not u.password and not u.query and not u.fragment
                and not any(c.isspace() or ord(c) < 32 for c in text))
    except ValueError:
        return False


def host_of(url: str) -> str:
    """从地址里取主机名，用作服务器配置的显示名。"""
    from urllib.parse import urlparse

    try:
        return urlparse(url).hostname or url
    except Exception:
        return url


#: 热键里允许出现、但名字和 Qt 枚举对不上的键
_HOTKEY_NAMES = {
    Qt.Key.Key_Space: "Space",
    Qt.Key.Key_Tab: "Tab",
    Qt.Key.Key_Return: "Enter",
    Qt.Key.Key_Enter: "Enter",
    Qt.Key.Key_Insert: "Ins",
    Qt.Key.Key_Delete: "Del",
    Qt.Key.Key_Home: "Home",
    Qt.Key.Key_End: "End",
    Qt.Key.Key_PageUp: "PgUp",
    Qt.Key.Key_PageDown: "PgDn",
}


class ElidedLabel(QLabel):
    """单行、超长自动省略的标签。

    路径这种又长又不能改的内容，塞进 QLabel 一换行就把整行撑成两行、行高乱掉
    （用户截图里 config.json 的路径就是这么折的）。这里固定单行、中间省略，
    完整内容放 tooltip，仍可选中复制。
    """

    def __init__(self, text: str = "", parent=None):
        super().__init__(parent)
        self._full = text
        self.setWordWrap(False)
        self.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.setToolTip(text)
        self._apply()

    def setText(self, text: str):                    # noqa: N802 - Qt 命名
        self._full = text or ""
        self.setToolTip(self._full)
        self._apply()

    def fullText(self) -> str:
        return self._full

    def resizeEvent(self, event):                    # noqa: N802 - Qt 命名
        super().resizeEvent(event)
        self._apply()

    def _apply(self):
        fm = self.fontMetrics()
        width = max(40, self.width())
        super().setText(fm.elidedText(self._full, Qt.TextElideMode.ElideMiddle, width))


class HotkeyEdit(QLineEdit):
    """快捷键输入框：点进来直接按组合键，不用手打「Ctrl+Alt+V」。

    手打字符串既难记又容易打错（大小写、空格、加号、键名写法），也没法当场验证。
    这里改成捕获按键：按住修饰键再按一个主键就记录下来；Backspace/Delete 清空
    （= 关闭热键）；Esc 放弃本次修改、恢复原值。
    存下来的字符串就是 `hotkey.parse_combo` 认识的那种写法（Ctrl+Alt+V）。
    """

    _MOD_KEYS = (Qt.Key.Key_Control, Qt.Key.Key_Alt, Qt.Key.Key_Shift, Qt.Key.Key_Meta,
                 Qt.Key.Key_AltGr)

    def __init__(self, text: str = "", parent=None):
        super().__init__(text, parent)
        self._saved = (text or "").strip()      # 当前生效值
        self._before_edit = self._saved         # 聚焦前的值（Esc 回到这里）
        self.setReadOnly(True)
        self.setPlaceholderText("点这里，然后按下组合键")
        self.setToolTip("点进输入框后直接按组合键；Backspace 清空 = 关闭热键；Esc 放弃修改")
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    # ------------------------------------------------------------------ 捕获
    def focusInEvent(self, event):                   # noqa: N802 - Qt 命名
        self._before_edit = self._saved
        super().focusInEvent(event)

    def keyPressEvent(self, event):                  # noqa: N802 - Qt 命名
        key = event.key()
        mods = event.modifiers()

        # Backspace 清空；Delete 只有不带修饰键时才算「清空」——
        # 带了修饰键它是合法的热键主键（Ctrl+Alt+Del）
        if key == Qt.Key.Key_Backspace or (key == Qt.Key.Key_Delete and not mods):
            self.set_value("")
            return
        if key == Qt.Key.Key_Escape:
            self.set_value(self._before_edit)
            self.clearFocus()
            return
        if key in self._MOD_KEYS:
            return                                    # 只按了修饰键，等主键

        name = _HOTKEY_NAMES.get(key)
        if name is None and Qt.Key.Key_F1 <= key <= Qt.Key.Key_F24:
            name = f"F{key - Qt.Key.Key_F1 + 1}"
        if name is None and (Qt.Key.Key_A <= key <= Qt.Key.Key_Z
                             or Qt.Key.Key_0 <= key <= Qt.Key.Key_9):
            # 直接用键码取字母数字：按住 Ctrl 时 event.text() 是控制字符，取不到 "S"
            name = chr(key)
        if not name:
            return

        parts = []
        if mods & Qt.KeyboardModifier.ControlModifier:
            parts.append("Ctrl")
        if mods & Qt.KeyboardModifier.AltModifier:
            parts.append("Alt")
        if mods & Qt.KeyboardModifier.ShiftModifier:
            parts.append("Shift")
        if mods & Qt.KeyboardModifier.MetaModifier:
            parts.append("Win")
        if not parts:
            return                                    # 必须带修饰键，否则等于普通打字

        self.set_value("+".join(parts + [name]))

    def set_value(self, text: str):
        self._saved = (text or "").strip()
        self.setText(self._saved)

    def value(self) -> str:
        return self.text().strip()


# --------------------------------------------------------------------------- 登录
class LoginDialog(dialog.DialogBase):
    def __init__(self, parent, profile, title="连接到 ClipSync 服务端", controller=None, registration_check=None,
                 config_mode=False):
        # 走 DialogBase：DWM 标题栏定制、固定宽度、程序图标（规范 §七.2）
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setWindowIcon(icons.app_icon())
        self.profile = profile
        self.controller = controller
        self.config_mode = config_mode
        self.registration_check = registration_check
        self.registration_snapshot = None
        #: 注册成功时由 RegisterDialog 交回：已登录的 client + 表单值
        self.registered_client = None
        self.registered_values = None
        self._running = False
        self.login_client = None
        self.login_values = None
        self.login_snapshot = None
        self.login_generation = None

        form = QFormLayout()
        if config_mode:
            self.ed_name = QLineEdit(profile.name or "")
            self.ed_name.setPlaceholderText("留空时使用服务器地址")
            form.addRow("显示名称", self.ed_name)
        self.ed_url = QLineEdit(profile.url or "")
        self.ed_url.setPlaceholderText("https://192.168.1.10:8787")
        self.ed_user = QLineEdit(profile.username)
        self.ed_pass = QLineEdit()
        self.ed_pass.setEchoMode(QLineEdit.EchoMode.Password)
        self.ed_ca = QLineEdit(profile.cafile)
        self.ed_pins = QLineEdit(", ".join(profile.pins))
        self.ed_pins.setPlaceholderText("可留空；建议填写服务端证书 SHA-256 指纹")
        self.cb_insecure = QCheckBox("允许明文 HTTP（仅限 127.0.0.1 调试）")
        self.cb_insecure.setChecked(profile.allow_insecure_http)
        self.cb_proxy = QCheckBox("使用系统代理（关闭更安全）")
        self.cb_proxy.setChecked(profile.use_system_proxy)

        form.addRow("服务端地址", self.ed_url)
        form.addRow("用户名", self.ed_user)
        form.addRow("密码（仅用于登录）" if config_mode else "密码", self.ed_pass)
        form.addRow("CA 证书文件", self.ed_ca)
        form.addRow("证书指纹锁定", self.ed_pins)
        form.addRow("", self.cb_insecure)
        form.addRow("", self.cb_proxy)

        btn_ca = QPushButton("选择 CA 文件")
        btn_ca.clicked.connect(self._pick_ca)
        btn_probe = QPushButton("探测服务端证书指纹")
        btn_probe.clicked.connect(self._probe)
        row = QHBoxLayout()
        row.addWidget(btn_ca)
        row.addWidget(btn_probe)
        row.addStretch(1)

        box = QDialogButtonBox()
        self.btn_login = box.addButton("保存" if config_mode else "登录", QDialogButtonBox.ButtonRole.AcceptRole)
        if config_mode:
            self.btn_immediate_login = box.addButton("登录并立即保存", QDialogButtonBox.ButtonRole.ActionRole)
            self.btn_immediate_login.clicked.connect(self._login_now)
        # 注册走独立对话框（不和登录挤在一起）：这里只留一个入口
        self.btn_register = box.addButton("注册新账号", QDialogButtonBox.ButtonRole.ActionRole)
        box.addButton("取消", QDialogButtonBox.ButtonRole.RejectRole)
        self.btn_login.setProperty("role", "primary")
        box.accepted.connect(self.accept)
        box.rejected.connect(self.reject)
        self.btn_register.clicked.connect(self._open_register)
        self.btn_register.setVisible(controller is not None)
        if config_mode:
            self.btn_immediate_login.setVisible(controller is not None)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 16)
        lay.setSpacing(10)
        lay.addLayout(form)
        lay.addLayout(row)
        hint = QLabel("保存只修改设置草稿，密码不会保存；登录或注册成功会立即保存账号及服务器配置，取消设置不能撤销。"
                      if config_mode else
                      "还没有账号？点「注册新账号」，用邀请码在这里建号。"
                      "密码不会上传：本地派生出「认证密钥」发送，服务器只保存它的散列值。")
        hint.setProperty("role", "muted")
        hint.setWordWrap(True)
        hint.setVisible(config_mode or controller is not None)
        lay.addWidget(hint)
        lay.addWidget(box)
        self.fit_form_screen()

    # ------------------------------------------------------------------ 注册
    def _open_register(self):
        """注册是独立的一步：新开对话框，不把登录框撑成两张表。"""
        if self.controller is None:
            return
        if self.registration_check is not None:
            try:
                self.registration_snapshot = self.registration_check()
            except Exception as exc:
                dialog.error(self, "请先保存服务器设置", str(exc))
                return
        if self.registration_check is not None and not dialog.confirm(
                self, "注册并保存", "注册成功后，账号及服务器配置会立即保存；取消设置不会撤销注册。", "继续注册"):
            return
        dlg = RegisterDialog(self, self.profile, self.controller, self.values())
        if dlg.exec() and dlg.client is not None:
            self.registered_client = dlg.client
            self.registered_values = dlg.registered
            # 注册用的地址 / 用户名带回本框，调用方直接按这套值写配置
            self.ed_url.setText(dlg.registered["url"])
            self.ed_user.setText(dlg.registered["username"])
            super().accept()

    # ------------------------------------------------------------------ 校验
    def accept(self):                                # noqa: N802 - Qt 命名
        if not self._running and self._valid_values():
            if self.config_mode and self.ed_pass.text() and not dialog.confirm(
                    self, "仅保存草稿", "密码仅用于登录，不会保存；继续仅保存服务器配置？", "继续保存"):
                return
            if self.config_mode:
                self.ed_pass.clear()
            super().accept()

    def _valid_values(self):
        url = normalize_server_url(self.ed_url.text())
        if not valid_server_url(url):
            dialog.error(self, "服务端地址无效",
                         "请手动填写完整的 http:// 或 https:// 地址，并检查主机名和端口。")
            return
        from clipsync_core.net import check_url
        try:
            check_url(url, self.cb_insecure.isChecked())
        except Exception as exc:
            dialog.error(self, "服务端地址不安全", str(exc))
            return
        if not self.ed_user.text().strip():
            dialog.error(self, "用户名还没填", "请填写服务端上已有的账号名。")
            return False
        return True

    def _login_now(self):
        if self._running or not self._valid_values():
            return
        values = self.values()
        password = values.pop("password")
        if not password:
            dialog.error(self, "密码还没填", "请输入密码以登录。")
            return
        try:
            snapshot = self.registration_check()
        except Exception as exc:
            dialog.error(self, "请先保存服务器设置", str(exc))
            return
        if not dialog.confirm(self, "登录并保存", "登录成功后，账号凭据及服务器配置会立即保存；取消设置不会撤销。", "继续登录"):
            return
        self._running = True
        self.setEnabled(False)
        conn = dict(values)
        device_id = self.controller.settings.device_id
        generation = self.controller._auth_generation

        def work():
            from clipsync_core.client import ClipSyncClient
            client = ClipSyncClient(conn["url"], cafile=conn["cafile"] or None, pins=conn["pins"],
                                    allow_insecure_http=conn["allow_insecure_http"], device_id=device_id,
                                    use_system_proxy=conn["use_system_proxy"])
            try:
                client.server_info()
                client.login(conn["username"], password)
            except Exception:
                self.controller.revoke_temporary_client(client)
                raise
            return client

        def done(client):
            self._running = False
            self.setEnabled(True)
            self.ed_pass.clear()
            self.login_client, self.login_values, self.login_snapshot = client, conn, snapshot
            self.login_generation = generation
            super(LoginDialog, self).accept()

        def failed(err):
            self._running = False
            self.setEnabled(True)
            self.ed_pass.clear()
            if getattr(self.controller, "_quitting", False):
                self.controller.log.warning("退出时登录失败：%s", err)
                super(LoginDialog, self).reject()
            else:
                dialog.error(self, "登录没有成功", str(err))

        try:
            self.controller.pool.submit(work, on_done=done, on_error=failed, finish_on_shutdown=True)
        except Exception as exc:
            failed(exc)

    def reject(self):
        if not self._running:
            super().reject()

    def closeEvent(self, event):
        if self._running:
            event.ignore()
        else:
            super().closeEvent(event)

    def _pick_ca(self):
        path, _ = QFileDialog.getOpenFileName(self, "选择 CA 证书", "", "证书文件 (*.pem *.crt *.cer)")
        if path:
            self.ed_ca.setText(path)

    def _probe(self):
        from urllib.parse import urlparse

        from clipsync_core.net import fetch_cert_fingerprints

        url = normalize_server_url(self.ed_url.text())
        if not valid_server_url(url):
            dialog.error(self, "服务端地址还没填对", "请手动填写完整的 http:// 或 https:// 地址并检查端口。")
            return
        u = urlparse(url)
        if u.scheme != "https":
            dialog.error(self, "无法探测证书", "证书指纹探测仅支持明确的 https:// 地址。")
            return
        if not u.hostname:
            dialog.error(self, "服务端地址还没填对",
                         "请先填写完整的服务端地址（含端口），再探测证书指纹。")
            return
        try:
            fps = fetch_cert_fingerprints(u.hostname, u.port or 443, self.ed_ca.text().strip() or None)
        except Exception as e:
            dialog.error(self, "探测不了这个服务端", str(e))
            return
        dialog.info(self, "服务端证书指纹",
                    "请核对后填入「证书指纹锁定」（可填多个，用逗号分隔）：\n\n"
                    + "\n".join(fps), icon="lock")

    def values(self):
        pins = [p.strip() for p in self.ed_pins.text().split(",") if p.strip()]
        values = {
            "url": normalize_server_url(self.ed_url.text()),
            "username": self.ed_user.text().strip(),
            "password": self.ed_pass.text(),
            "cafile": self.ed_ca.text().strip(),
            "pins": pins,
            "allow_insecure_http": self.cb_insecure.isChecked(),
            "use_system_proxy": self.cb_proxy.isChecked(),
        }
        if self.config_mode:
            values["name"] = self.ed_name.text().strip()
        return values


#: 用户名规则与服务端一致（`USERNAME_RE`）：小写字母 / 数字 / . _ -，3~32 位
USERNAME_RE = re.compile(r"^[a-z0-9._-]{3,32}$")
#: 密码下限：服务端拿不到密码（零知识），只能在这里把关
MIN_PASSWORD = 8


class RegisterDialog(dialog.DialogBase):
    """注册新账号 —— 独立对话框，不和登录挤在同一张表里。

    零知识架构下「建号」只能在有密码的这一侧做：本地派生 auth_key、
    用主密钥包住 DEK，再把结果发给服务端。服务端拿不到密码，也就没法替你建号
    （所以运维那边没有「管理员加用户」这种命令）。

    注册成功后把**已登录的 client** 交回 LoginDialog，调用方直接接管，
    用户不用再回上一页手动登录一次。
    """

    def __init__(self, parent, profile, controller, values: Optional[dict] = None):
        super().__init__(parent)
        self.setWindowTitle("注册 ClipSync 账号")
        self.setWindowIcon(icons.app_icon())
        self.controller = controller
        self.client = None           # 成功后：已登录的 client
        self.registered = None       # 成功后：要写回配置的表单值
        self._running = False

        v = values or {}
        # 显示名称只作为本地配置传递，不参与服务端注册。
        self._profile_name = v.get("name")
        # 连接设置沿用登录框（CA / 指纹 / 明文 HTTP 不在这一步重填）
        self._conn = {
            "cafile": v.get("cafile", profile.cafile),
            "pins": list(v.get("pins", profile.pins)),
            "allow_insecure_http": v.get("allow_insecure_http", profile.allow_insecure_http),
            "use_system_proxy": v.get("use_system_proxy", profile.use_system_proxy),
        }

        form = QFormLayout()
        self.ed_url = QLineEdit(v.get("url") or profile.url or "")
        self.ed_url.setPlaceholderText("https://192.168.1.10:8787")
        self.ed_token = QLineEdit()
        self.ed_token.setPlaceholderText("服务端开放注册时留空")
        self.ed_user = QLineEdit(v.get("username") or "")
        self.ed_user.setPlaceholderText("3–32 位小写字母 / 数字 / . _ -")
        self.ed_pass = QLineEdit()
        self.ed_pass.setEchoMode(QLineEdit.EchoMode.Password)
        self.ed_pass.setPlaceholderText(f"至少 {MIN_PASSWORD} 位")
        self.ed_pass2 = QLineEdit()
        self.ed_pass2.setEchoMode(QLineEdit.EchoMode.Password)
        self.ed_pass2.setPlaceholderText("再输一次")

        form.addRow("服务端地址", self.ed_url)
        form.addRow("邀请码", self.ed_token)
        form.addRow("用户名", self.ed_user)
        form.addRow("密码", self.ed_pass)
        form.addRow("确认密码", self.ed_pass2)

        box = QDialogButtonBox()
        self.btn_ok = box.addButton("注册并登录", QDialogButtonBox.ButtonRole.AcceptRole)
        self.btn_cancel = box.addButton("取消", QDialogButtonBox.ButtonRole.RejectRole)
        self.btn_ok.setProperty("role", "primary")
        self.btn_ok.clicked.connect(self._submit)
        self.btn_cancel.clicked.connect(self.reject)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 16)
        lay.setSpacing(10)
        lay.addLayout(form)
        hint = QLabel("密码不会上传：本机派生出「认证密钥」再发给服务端，服务器只保存它的散列值。"
                      "连接设置（CA 证书 / 指纹锁定 / 明文 HTTP）沿用上一页。")
        hint.setProperty("role", "muted")
        hint.setWordWrap(True)
        lay.addWidget(hint)
        self.lbl_state = QLabel("")
        self.lbl_state.setProperty("role", "hint")
        self.lbl_state.setWordWrap(True)
        lay.addWidget(self.lbl_state)
        lay.addWidget(box)
        self.fit_form_screen()

    # ------------------------------------------------------------------ 提交
    def _busy(self, on: bool):
        self._running = on
        for w in (self.ed_url, self.ed_token, self.ed_user, self.ed_pass, self.ed_pass2):
            w.setEnabled(not on)
        self.btn_ok.setEnabled(not on)
        self.btn_cancel.setEnabled(not on)

    def _submit(self):
        url = normalize_server_url(self.ed_url.text())
        if not valid_server_url(url):
            dialog.error(self, "服务端地址无效",
                         "请手动填写完整的 http:// 或 https:// 地址，并检查主机名和端口。")
            return
        from clipsync_core.net import check_url
        try:
            check_url(url, self._conn["allow_insecure_http"])
        except Exception as exc:
            dialog.error(self, "服务端地址不安全", str(exc))
            return
        user = self.ed_user.text().strip().lower()
        if not USERNAME_RE.match(user):
            dialog.error(self, "用户名不符合规则",
                         "用户名要 3–32 位，只能用「小写字母、数字、点、下划线、连字符」"
                         "（例如 rex、rex.lee、rex_2026）。")
            return
        pwd = self.ed_pass.text()
        if len(pwd) < MIN_PASSWORD:
            dialog.error(self, "密码太短", f"密码至少 {MIN_PASSWORD} 位，否则容易被离线穷举。")
            return
        if pwd != self.ed_pass2.text():
            dialog.error(self, "两次输入的密码不一致",
                         "请把「确认密码」改成和「密码」一样的，再注册一次。")
            return

        token = self.ed_token.text().strip()
        self.ed_user.setText(user)
        self._busy(True)
        self.lbl_state.setText("正在本地派生密钥并注册（PBKDF2 需要几秒）…")
        conn = dict(self._conn)

        def work():
            from clipsync_core.client import ClipSyncClient

            c = ClipSyncClient(url, cafile=conn["cafile"] or None, pins=conn["pins"],
                               allow_insecure_http=conn["allow_insecure_http"],
                               device_id=self.controller.settings.device_id,
                               use_system_proxy=conn["use_system_proxy"])
            c.register(user, pwd, token=token or None)
            return c

        def done(c):
            self.client = c
            self.registered = {"url": url, "username": user, **conn}
            if self._profile_name is not None:
                self.registered["name"] = self._profile_name
            self.lbl_state.setText("")
            self._busy(False)
            self.accept()

        def failed(err):
            self._busy(False)
            self.lbl_state.setText("")
            # 服务端的报错本来就是人话（「注册令牌不正确」「用户名已存在」），原样给用户看
            if getattr(self.controller, "_quitting", False):
                self.controller.log.warning("退出时注册失败：%s", err)
                super(RegisterDialog, self).reject()
            else:
                dialog.error(self, "注册没有成功", str(err))

        self.controller.pool.submit(work, on_done=done, on_error=failed, finish_on_shutdown=True)

    def reject(self):
        if not self._running:
            super().reject()

    def closeEvent(self, event):        # noqa: N802 - Qt 命名
        # 注册线程还在跑时别让窗口消失：回调落到已销毁的控件上会崩
        if self._running:
            event.ignore()
            return
        super().closeEvent(event)


# --------------------------------------------------------------------------- 设置
class ProfileDelegate(QStyledItemDelegate):
    """服务器信息按统一列绘制，保留列表的选择和键盘导航。"""

    def natural_column_widths(self, metrics):
        model = self.parent().model()
        desired = [0, 0, 0]
        for row in range(model.rowCount()):
            fields = model.index(row, 0).data(Qt.ItemDataRole.UserRole + 1)
            if fields:
                for i, text in enumerate(fields[1:]):
                    desired[i] = max(desired[i], metrics.horizontalAdvance(text) + 4)
        return desired

    def column_widths(self, metrics, available):
        desired = self.natural_column_widths(metrics)
        widths = [0, 0, 0]
        remaining = max(0, available)
        pending = set(range(3))
        while pending:
            share = remaining // len(pending)
            fits = [i for i in pending if desired[i] <= share]
            if not fits:
                for i in sorted(pending):
                    widths[i] = remaining // len(pending)
                    remaining -= widths[i]
                    pending.remove(i)
                break
            for i in fits:
                widths[i] = desired[i]
                remaining -= widths[i]
                pending.remove(i)
        return widths

    def paint(self, painter, option, index):
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        fields = index.data(Qt.ItemDataRole.UserRole + 1)
        opt.text = ""
        style = opt.widget.style() if opt.widget else QApplication.style()
        style.drawControl(QStyle.ControlElement.CE_ItemViewItem, opt, painter, opt.widget)
        if not fields:
            return
        painter.save()
        painter.setClipRect(option.rect)
        if opt.state & QStyle.StateFlag.State_Selected:
            painter.fillRect(option.rect, QColor(Theme.accent_soft))
        painter.setPen(QColor(INK))
        rect = option.rect.adjusted(8, 0, -8, 0)
        marker_width = opt.fontMetrics.horizontalAdvance("当前") + 8
        gap = 12
        available = max(0, rect.width() - marker_width - gap * 2)
        widths = self.column_widths(opt.fontMetrics, available)
        painter.drawText(QRect(rect.x(), rect.y(), marker_width, rect.height()),
                         int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft), fields[0])
        x = rect.x() + marker_width
        for text, width in zip(fields[1:], widths):
            clipped = opt.fontMetrics.elidedText(text, Qt.TextElideMode.ElideRight, max(0, width))
            painter.drawText(QRect(x, rect.y(), width, rect.height()),
                             int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft), clipped)
            x += width + gap
        painter.restore()


class SettingsDialog(dialog.DialogBase):
    def __init__(self, parent, settings, controller):
        # 走 DialogBase：DWM 标题栏定制、固定尺寸、程序图标（规范 §七.2）
        super().__init__(parent)
        self.settings = copy.deepcopy(settings)
        self._server_baseline = self._server_state(settings)
        self.controller = controller
        self.setWindowTitle("ClipSync 设置")
        self.setObjectName("settingsDialog")
        self.setStyleSheet("""
            #settingsDialog QGroupBox { padding: 0; }
            #settingsDialog QLineEdit, #settingsDialog QSpinBox, #settingsDialog QComboBox {
                padding-top: 3px; padding-bottom: 3px; min-height: 18px;
            }
        """)
        self.setWindowIcon(icons.app_icon())
        self._test_generation = 0
        tabs = QTabWidget(self)
        for page, title in ((self._server_tab(), "服务器"), (self._sync_tab(), "同步"),
                            (self._startup_tab(), "启动与存储"), (self._advanced_tab(), "高级与安全")):
            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setFrameShape(QFrame.Shape.NoFrame)
            page.setMinimumWidth(page.minimumSizeHint().width())
            scroll.setWidget(page)
            tabs.addTab(scroll, title)
        # 登录状态可能在「服务器」页发生变化，切回高级页时重算按钮可用性
        # 注意：窗口高度按「四页里最高的一页」一次写死，切页不再改高度
        tabs.currentChanged.connect(lambda _i: self._sync_account_buttons())
        self.tabs = tabs

        box = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        save = box.button(QDialogButtonBox.StandardButton.Save)
        save.setText("保存")
        save.setProperty("role", "primary")
        box.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
        box.accepted.connect(self.accept)
        box.rejected.connect(self.reject)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 16, 18, 14)
        lay.setSpacing(12)
        lay.addWidget(tabs)
        lay.addWidget(box)
        self.fit_form_screen()

    def fit_form_screen(self):
        screen = self.screen() or QApplication.primaryScreen()
        area = screen.availableGeometry() if screen else QRect(0, 0, 800, 700)
        cap_w = max(1, area.width() - 40)
        cap_h = max(1, area.height() - 80)
        margins = self.layout().contentsMargins()
        pages = [self.tabs.widget(i).widget() for i in range(self.tabs.count())]
        page_width = max(page.sizeHint().width() for page in pages)
        tab_width = self.tabs.tabBar().sizeHint().width()
        box = self.findChild(QDialogButtonBox)
        padding = margins.left() + margins.right() + 24
        metrics = self.list_profiles.fontMetrics()
        columns = self.list_profiles.itemDelegate().natural_column_widths(metrics)
        profile_width = (sum(columns) + metrics.horizontalAdvance("当前") + 8 + 24 + 16
                         + self.list_profiles.frameWidth() * 2 + 80)
        natural = max(page_width + padding, tab_width + padding,
                      box.sizeHint().width() + padding, min(profile_width, 760))
        width = min(cap_w, dialog.content_width(self, [], 0, natural))
        vertical = width < 430
        self.account_buttons_layout.setDirection(
            QHBoxLayout.Direction.TopToBottom if vertical else QHBoxLayout.Direction.LeftToRight)
        for button in (self.b_pwd, self.b_dev, self.b_logout):
            button.setMaximumWidth(button.minimumWidth() if vertical else 16777215)
            self.account_buttons_layout.setAlignment(button, Qt.AlignmentFlag.AlignLeft if vertical else Qt.AlignmentFlag(0))
        # 高度统一按「四页里需求最高的一页」一次写死，切页不重算、不跳变。
        # 先固定宽度，让各页在真实宽度下报告 sizeHint，否则按窄宽度量出来的高度会偏小。
        self.setFixedWidth(width)
        self.layout().activate()
        page_width_available = max([p.minimumWidth() for p in pages] + [width - padding])
        tallest = 0
        for page in pages:
            page.setFixedWidth(page_width_available)
            self.layout().activate()
            lay = page.layout()
            lay_h = lay.sizeHint().height() if lay else 0
            if lay:
                cm = lay.contentsMargins()
                lay_h += cm.top() + cm.bottom()
            _need = max(page.sizeHint().height(), lay_h)
            tallest = max(tallest, _need)
            page.setMinimumWidth(page.minimumSizeHint().width())
            page.setMaximumWidth(16777215)
        # chrome = 窗口高 - 视口高，实测约 92~94：用真实控件高度算，末尾留 4px 防 DPI 舍入触发滚动
        chrome = (margins.top() + margins.bottom() + self.layout().spacing()
                  + box.sizeHint().height() + self.tabs.tabBar().sizeHint().height() + 4)
        self.setFixedSize(width, min(cap_h, tallest + chrome))

    # ---------------------------------------------------------------- 生命周期
    def showEvent(self, event):                      # noqa: N802 - Qt 命名
        super().showEvent(event)
        # 打开设置先摘掉全局热键：RegisterHotKey 是**系统级**拦截，
        # 不摘的话在输入框里按 Ctrl+Alt+V 会被系统直接吃掉，永远录不到三个键
        self.controller.suspend_hotkey()

    def done(self, result):                          # noqa: N802 - Qt 命名
        # 关掉设置再把热键装回去（保存过就是新键，取消就是旧键）
        self._test_generation += 1
        self.btn_test.setEnabled(True)
        if not getattr(self.controller, "_quitting", False):
            self.controller.resume_hotkey()
        super().done(result)

    # ---------------------------------------------------------------- 服务器
    def _server_tab(self):
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(4, 10, 4, 4)
        self.list_profiles = QListWidget()
        self.list_profiles.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.list_profiles.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list_profiles.setMinimumWidth(0)
        self.list_profiles.setItemDelegate(ProfileDelegate(self.list_profiles))
        self._reload_profiles(self.settings.active)
        lay.addWidget(QLabel("服务器配置（可保存多套，随时切换）"))
        lay.addWidget(self.list_profiles, 1)

        row = QHBoxLayout()
        b_add = QPushButton("新增")
        b_edit = QPushButton("编辑")
        b_del = QPushButton("删除")
        b_use = QPushButton("切换到此服务器")
        self.btn_test = QPushButton("测试连接")
        b_add.clicked.connect(self._add)
        b_edit.clicked.connect(self._edit)
        b_del.clicked.connect(self._del)
        b_use.clicked.connect(self._use)
        self.btn_test.clicked.connect(self._test)
        for b in (b_add, b_edit, b_del, b_use, self.btn_test):
            row.addWidget(b)
        lay.addLayout(row)
        self._delete_target = None
        self._delete_confirmation = QWidget()
        confirm_row = QHBoxLayout(self._delete_confirmation)
        confirm_row.setContentsMargins(0, 0, 0, 0)
        self._delete_label = QLabel()
        self._delete_label.setWordWrap(True)
        confirm_delete = QPushButton("确认删除")
        cancel_delete = QPushButton("取消")
        confirm_delete.clicked.connect(self._confirm_delete)
        cancel_delete.clicked.connect(self._cancel_delete)
        confirm_row.addWidget(self._delete_label, 1)
        confirm_row.addWidget(confirm_delete)
        confirm_row.addWidget(cancel_delete)
        self._delete_confirmation.hide()
        lay.addWidget(self._delete_confirmation)
        self.list_profiles.currentRowChanged.connect(self._profile_selection_changed)

        # 延迟自动刷新间隔：放在服务器页，因为它只影响「连接」卡片上的延迟读数
        self.sp_latency = self._spin(0, 3600, int(getattr(self.settings, "latency_refresh_seconds", 60)))
        hint_lat = QLabel("0 = 只手动刷新")
        hint_lat.setProperty("role", "hint")
        lay.addLayout(self._row("延迟刷新（秒）", self.sp_latency, hint_lat))

        self.lbl_server = QTextEdit()
        self.lbl_server.setReadOnly(True)
        self.lbl_server.setFrameShape(QFrame.Shape.NoFrame)
        self.lbl_server.setStyleSheet("background: transparent;")
        self.lbl_server.setWordWrapMode(QTextOption.WrapMode.WrapAnywhere)
        self.lbl_server.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.lbl_server.setFixedHeight(self.lbl_server.fontMetrics().lineSpacing() * 3 + 12)
        lay.addWidget(self.lbl_server)
        return w

    def _reload_profiles(self, select: int = -1):
        """重建服务器列表；select 指定重建后要选中的行（默认不动）。"""
        self.list_profiles.clear()
        for i, p in enumerate(self.settings.profiles):
            mark = "当前 " if i == self.settings.active else ""
            url = p.url or "未配置服务器"
            who = p.username or "未登录"
            if p.server_version:
                who += f" · 服务端 v{p.server_version}"
            item = QListWidgetItem(f"{mark}{p.name}　—　{url}　（{who}）")
            item.setToolTip(f"<p>{html.escape(item.text())}</p>")
            item.setData(Qt.ItemDataRole.UserRole, i)
            item.setData(Qt.ItemDataRole.UserRole + 1,
                         ("当前" if i == self.settings.active else "", p.name, url, f"（{who}）"))
            self.list_profiles.addItem(item)
        if 0 <= select < self.list_profiles.count():
            self.list_profiles.setCurrentRow(select)

    def _current_index(self):
        it = self.list_profiles.currentItem()
        return int(it.data(Qt.ItemDataRole.UserRole)) if it else -1

    @staticmethod
    def _server_state(settings):
        profiles = copy.deepcopy(settings.profiles)
        for profile in profiles:
            profile.server_version = ""
        return profiles, settings.active

    def _registration_snapshot(self):
        if self._server_state(self.settings) != self._server_state(self.controller.settings):
            raise ValueError("服务器设置有未保存的更改，请先保存设置再登录或注册。")
        return self.controller.registration_settings_snapshot()

    def _save_login_result(self, index, dlg):
        from clipsync_win.app import CredentialSavedError

        try:
            if dlg.login_generation != self.controller._auth_generation:
                raise ValueError("登录期间连接状态发生变化，请重试。")
            i = self.controller.save_registered_profile(index, dlg.login_values, dlg.login_client,
                                                        dlg.login_snapshot, login=True)
        except CredentialSavedError as exc:
            dialog.error(self, "登录后本地保存未完成", str(exc))
            return
        except Exception as exc:
            self.controller.revoke_temporary_client(dlg.login_client)
            dialog.error(self, "登录后本地保存未完成", str(exc))
            return
        self.settings.profiles = copy.deepcopy(self.controller.settings.profiles)
        self.settings.active = self.controller.settings.active
        self._server_baseline = self._server_state(self.controller.settings)
        self._reload_profiles(i)
        if i == self.settings.active:
            self.lbl_server.setPlainText("已登录当前服务器并立即保存配置。")
        else:
            self.lbl_server.setPlainText("账号凭据及服务器配置已保存；当前服务器未切换。")

    def _add(self):
        from clipsync_win.config import Profile

        dlg = LoginDialog(self, Profile(name=""), "新增服务器", self.controller,
                          self._registration_snapshot, config_mode=True)
        if dlg.exec():
            if dlg.login_client is not None:
                self._save_login_result(None, dlg)
                return
            if dlg.registered_client is not None:
                try:
                    i = self.controller.save_registered_profile(None, dlg.registered_values,
                                                                dlg.registered_client, dlg.registration_snapshot)
                except Exception as exc:
                    dialog.error(self, "账号已注册，本地保存未完成",
                                 f"{exc}\n请勿重复注册，可使用原密码手动登录。")
                    return
                self.settings.profiles = copy.deepcopy(self.controller.settings.profiles)
                self.settings.active = self.controller.settings.active
                self._server_baseline = self._server_state(self.controller.settings)
                self._reload_profiles(i)
                return
            v = dlg.values()
            p = Profile(name=v["name"] or host_of(v["url"]) or "服务器", url=v["url"],
                        username=v["username"], cafile=v["cafile"],
                        pins=v["pins"], allow_insecure_http=v["allow_insecure_http"],
                        use_system_proxy=v.get("use_system_proxy", False))
            self.settings.profiles.append(p)
            self._reload_profiles(len(self.settings.profiles) - 1)

    def _edit(self):
        i = self._current_index()
        if i < 0:
            return
        p = self.settings.profiles[i]
        old_url = p.url
        dlg = LoginDialog(self, p, "编辑服务器", self.controller,
                          self._registration_snapshot, config_mode=True)
        if dlg.exec():
            if dlg.login_client is not None:
                self._save_login_result(i, dlg)
                return
            if dlg.registered_client is not None:
                try:
                    i = self.controller.save_registered_profile(i, dlg.registered_values,
                                                                dlg.registered_client, dlg.registration_snapshot)
                except Exception as exc:
                    dialog.error(self, "账号已注册，本地保存未完成",
                                 f"{exc}\n请勿重复注册，可使用原密码手动登录。")
                    return
                self.settings.profiles = copy.deepcopy(self.controller.settings.profiles)
                self.settings.active = self.controller.settings.active
                self._server_baseline = self._server_state(self.controller.settings)
                self._reload_profiles(i)
                return
            v = dlg.values()
            p.url, p.username, p.cafile = v["url"], v["username"], v["cafile"]
            p.pins, p.allow_insecure_http = v["pins"], v["allow_insecure_http"]
            p.use_system_proxy = v.get("use_system_proxy", False)
            p.name = v["name"] or host_of(p.url) or "服务器"
            # 地址变了，旧版本号不再可信
            if p.url != old_url:
                p.server_version = ""
            self._reload_profiles(i)
            self.lbl_server.setPlainText(f"已修改「{p.name}」的草稿，请在设置窗口保存")

    def _profile_selection_changed(self, _row):
        self._test_generation += 1
        self.btn_test.setEnabled(True)
        self._cancel_delete()
        if hasattr(self, "lbl_server"):
            self._set_test_result("")

    def _cancel_delete(self):
        self._delete_target = None
        self._delete_confirmation.hide()

    def _del(self):
        i = self._current_index()
        if i < 0 or len(self.settings.profiles) <= 1:
            return
        p = self.settings.profiles[i]
        self._delete_target = p
        consequence = "保存后将切换到另一服务器或断开连接。" if i == self.settings.active else "保存后生效。"
        self._delete_label.setText(f"删除「{p.name}」（{p.url or '未配置服务器'}）？{consequence}")
        self._delete_confirmation.show()

    def _confirm_delete(self):
        i = self._current_index()
        if i < 0 or self.settings.profiles[i] is not self._delete_target:
            self._cancel_delete()
            return
        self.settings.profiles.pop(i)
        if i < self.settings.active:
            self.settings.active -= 1
        elif i == self.settings.active:
            self.settings.active = min(i, len(self.settings.profiles) - 1)
        self._cancel_delete()
        self._reload_profiles(min(i, len(self.settings.profiles) - 1))

    def _use(self):
        i = self._current_index()
        if i < 0:
            return
        self.settings.active = i
        self._reload_profiles(i)
        p = self.settings.profiles[i]
        self._set_test_result(f"已选择「{p.name}」，保存后切换服务器")

    def _test(self):
        i = self._current_index()
        if i < 0:
            i = self.settings.active
        if not (0 <= i < len(self.settings.profiles)):
            return
        p = self.settings.profiles[i]
        tested_url = p.url
        self._test_generation += 1
        generation = self._test_generation
        self._set_test_result(f"正在测试「{p.name}」…")
        # 禁用焦点按钮前先把焦点交回列表，避免 Qt 将延迟数字框全选。
        if self.btn_test.hasFocus():
            self.list_profiles.setFocus(Qt.FocusReason.OtherFocusReason)
        self.btn_test.setEnabled(False)

        def done(text: Optional[str]):
            try:
                if generation != self._test_generation:
                    return
                self.btn_test.setEnabled(True)
                if text is None:
                    self._set_test_result("测试已取消，请重新测试。")
                    return
                if (i >= len(self.settings.profiles) or self.settings.profiles[i] is not p
                        or p.url != tested_url or self._current_index() != i):
                    return
                self._set_test_result(text)
            except RuntimeError:
                pass

        self.controller.test_profile(p, done)

    def _set_test_result(self, text: str):
        """在固定高度的可滚动区域显示完整连接结果。"""
        try:
            self.lbl_server.setPlainText(text)
            self.lbl_server.setToolTip(f"<p>{html.escape(text)}</p>")
        except RuntimeError:
            pass                                # 对话框已经关掉了

    # ---------------------------------------------------------------- 排版小工具
    #: 输入框统一宽度（数字框、下拉框都用它，看起来才是一排）
    FIELD_W = 240
    #: 左侧标签列统一宽度（自己摆 HBox 比 QFormLayout 更好控：各页对齐一致）
    LABEL_W = 96

    def _row(self, label: str, *widgets, stretch: bool = True) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)
        if label:
            lbl = QLabel(label)
            lbl.setFixedWidth(self.LABEL_W)
            row.addWidget(lbl)
        for w in widgets:
            row.addWidget(w)
        if stretch:
            row.addStretch(1)
        return row

    def _spin(self, lo: int, hi: int, value: int) -> QSpinBox:
        """统一规格的数字框：去掉上下箭头（滚轮/直接输入就够）、固定宽度。

        单位写在标签里（「体积上限（MB）」），不在框里挂后缀 ——
        后缀会把框撑得更宽，而且数字跟着后缀一起滚，读起来更乱。
        """
        sp = QSpinBox()
        sp.setRange(lo, hi)
        digits = max(len(str(lo)), len(str(hi)))
        sp.setFixedWidth(max(64, sp.fontMetrics().horizontalAdvance("8" * digits) + 28))
        sp.setValue(value)
        # 上下箭头由 QSS 收成 0 宽（见 theme.py）。不能用 setButtonSymbols(NoButtons)：
        # 那样配合 QSS 时编辑区会被算成 0 宽，数字直接不显示（实测）。
        return sp

    # ---------------------------------------------------------------- 同步
    def _sync_tab(self):
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(4, 10, 4, 4)
        lay.setSpacing(10)

        g1 = QGroupBox("自动上传")
        c1 = QVBoxLayout(g1)
        c1.setContentsMargins(12, 8, 12, 8)
        c1.setSpacing(6)

        self.cb_auto = QCheckBox("开启（剪贴板变化时自动上传）")
        self.cb_auto.setChecked(self.settings.auto_upload)
        c1.addWidget(self.cb_auto)

        self.cb_auto_text = QCheckBox("文本")
        self.cb_auto_image = QCheckBox("图片")
        self.cb_auto_file = QCheckBox("文件")
        self.cb_auto_text.setChecked(self.settings.auto_upload_text)
        self.cb_auto_image.setChecked(self.settings.auto_upload_image)
        self.cb_auto_file.setChecked(self.settings.auto_upload_file)
        kinds = QHBoxLayout()
        kinds.setContentsMargins(0, 0, 0, 0)
        kinds.setSpacing(14)
        for cb in (self.cb_auto_text, self.cb_auto_image, self.cb_auto_file):
            kinds.addWidget(cb)
        kinds.addStretch(1)

        # 标签 + 三个勾选框：用同一个 HBox，左缘与其它行的字段列对齐
        row_kinds = QHBoxLayout()
        row_kinds.setContentsMargins(0, 0, 0, 0)
        row_kinds.setSpacing(8)
        lbl_kinds = QLabel("监听类型")
        lbl_kinds.setFixedWidth(self.LABEL_W)
        row_kinds.addWidget(lbl_kinds)
        row_kinds.addLayout(kinds)
        c1.addLayout(row_kinds)

        self.sp_auto_max = self._spin(1, 512, self.settings.auto_max_bytes // (1024 * 1024))
        c1.addLayout(self._row("体积上限（MB）", self.sp_auto_max))

        self.sp_debounce = self._spin(100, 10000, self.settings.auto_debounce_ms)
        c1.addLayout(self._row("防抖延迟（毫秒）", self.sp_debounce))
        lay.addWidget(g1)

        server_group = QGroupBox("服务器同步")
        server_layout = QGridLayout(server_group)
        server_layout.setContentsMargins(12, 8, 12, 8)
        self.cb_history_sync = QCheckBox("自动同步服务器历史列表")
        self.cb_history_sync.setChecked(self.settings.auto_history_sync)
        server_layout.addWidget(self.cb_history_sync, 0, 0, 1, 3)
        history_label = QLabel("历史同步间隔（秒）")
        sync_label = QLabel("最新内容接收间隔（秒）")
        self.sp_history_interval = self._spin(1, 3600, self.settings.history_sync_interval_seconds)
        server_layout.addWidget(history_label, 1, 0)
        server_layout.addWidget(self.sp_history_interval, 1, 1)

        self.cb_auto_sync = QCheckBox("自动接收服务器最新内容到剪贴板")
        self.cb_auto_sync.setChecked(self.settings.auto_sync)
        server_layout.addWidget(self.cb_auto_sync, 2, 0, 1, 3)
        self.sp_sync_interval = self._spin(1, 3600, self.settings.auto_sync_interval_seconds)
        server_layout.addWidget(sync_label, 3, 0)
        server_layout.addWidget(self.sp_sync_interval, 3, 1)
        server_layout.setColumnStretch(2, 1)
        hint_sync = QLabel("开启后，服务器最新符合条件的新内容会自动写入本机剪贴板，可能覆盖现有内容。")
        hint_sync.setProperty("role", "hint")
        hint_sync.setWordWrap(True)
        server_layout.addWidget(hint_sync, 4, 0, 1, 3)
        lay.addWidget(server_group)

        g2 = QGroupBox("上传与预览")
        c2 = QVBoxLayout(g2)
        c2.setContentsMargins(12, 8, 12, 8)
        c2.setSpacing(6)

        self.sp_ttl = self._spin(60, 30 * 86400, self.settings.default_ttl)
        c2.addLayout(self._row("默认有效期（秒）", self.sp_ttl))

        self.cb_thumb = QCheckBox("为图片生成加密缩略图（历史列表里显示，仍为密文）")
        self.cb_thumb.setChecked(self.settings.thumbnails)
        c2.addWidget(self.cb_thumb)

        # 文本预览遮罩：列表常出现在会议室 / 共享屏上，整段明文摊着就是泄密
        self.cb_mask = QCheckBox("隐藏文本内容（列表只露开头几个字，其余用 ● 遮住）")
        self.cb_mask.setChecked(bool(getattr(self.settings, "mask_text_preview", True)))
        c2.addWidget(self.cb_mask)

        self.sp_history = self._spin(10, 200, self.settings.history_limit)
        c2.addLayout(self._row("历史拉取条数", self.sp_history))
        lay.addWidget(g2)
        lay.addStretch(1)
        return w

    # ---------------------------------------------------------------- 启动与存储
    def _startup_tab(self):
        from clipsync_win import paths, registry
        from clipsync_win.config import START_MODE_LABELS

        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(4, 10, 4, 4)
        lay.setSpacing(10)

        g1 = QGroupBox("启动与后台")
        c1 = QVBoxLayout(g1)
        c1.setContentsMargins(12, 8, 12, 8)
        c1.setSpacing(6)

        self.cb_autostart = QCheckBox("开机自启动（登录 Windows 后自动运行）")
        # 状态以注册表为准，而不是「上次点的开关」——用户可能在任务管理器里禁用了它
        self.cb_autostart.setChecked(registry.is_autostart_enabled())
        c1.addWidget(self.cb_autostart)

        self.cmb_start_mode = QComboBox()
        for key in ("silent", "tray", "window"):
            self.cmb_start_mode.addItem(START_MODE_LABELS[key], key)
        idx = self.cmb_start_mode.findData(self.settings.start_mode)
        self.cmb_start_mode.setCurrentIndex(max(0, idx))
        self.cmb_start_mode.setFixedWidth(self.FIELD_W)
        c1.addLayout(self._row("启动时", self.cmb_start_mode))

        self.cb_minimize = QCheckBox("点击关闭按钮时最小化到托盘，继续在后台运行")
        self.cb_minimize.setChecked(self.settings.minimize_to_tray)
        c1.addWidget(self.cb_minimize)

        hint1 = QLabel("「静默启动」不显示窗口、不弹任何对话框，只驻留托盘；"
                       "手动双击程序图标仍会正常打开主窗口。")
        hint1.setProperty("role", "hint")
        hint1.setWordWrap(True)
        c1.addWidget(hint1)
        lay.addWidget(g1)

        # ---- 存储位置
        g2 = QGroupBox("存储位置")
        c2 = QVBoxLayout(g2)
        c2.setContentsMargins(12, 8, 12, 8)
        c2.setSpacing(6)

        # 配置文件：单行省略 + 打开按钮（路径不再折两行）
        val_cfg = ElidedLabel(paths.settings_file())
        btn_cfg = QPushButton("打开")
        btn_cfg.setFixedWidth(64)
        btn_cfg.clicked.connect(lambda: self.controller.open_config_dir(parent=self))
        row_cfg = QHBoxLayout()
        row_cfg.setContentsMargins(0, 0, 0, 0)
        row_cfg.setSpacing(8)
        lbl_cfg = QLabel("配置文件")
        lbl_cfg.setFixedWidth(self.LABEL_W)
        row_cfg.addWidget(lbl_cfg)
        row_cfg.addWidget(val_cfg, 1)
        row_cfg.addWidget(btn_cfg)
        c2.addLayout(row_cfg)

        # 数据目录：输入框吃掉剩余宽度，三个按钮跟在后头
        self.ed_storage = QLineEdit(self.settings.storage_root)
        self.ed_storage.setPlaceholderText(paths.default_data_root())
        self.ed_storage.setToolTip("留空 = 使用默认位置")
        b_browse = QPushButton("浏览")
        b_default = QPushButton("默认")
        b_open = QPushButton("打开")
        for b in (b_browse, b_default, b_open):
            b.setFixedWidth(56)
        b_browse.clicked.connect(self._pick_storage)
        b_default.clicked.connect(lambda: self.ed_storage.setText(""))
        b_open.clicked.connect(lambda: self.controller.open_data_dir(parent=self))
        # 这一行要手动拼：输入框必须吃掉剩余宽度（用 _row 的话它只拿 sizeHint，会被挤成一小截）
        row_data = QHBoxLayout()
        row_data.setContentsMargins(0, 0, 0, 0)
        row_data.setSpacing(8)
        lbl_data = QLabel("数据目录")
        lbl_data.setFixedWidth(self.LABEL_W)
        row_data.addWidget(lbl_data)
        row_data.addWidget(self.ed_storage, 1)
        for b in (b_browse, b_default, b_open):
            row_data.addWidget(b)
        c2.addLayout(row_data)

        cfg_note = ("配置随安装目录" if paths.is_portable_config()
                    else f"安装目录不可写，配置已回落到 {paths.config_dir()}")
        hint2 = QLabel(f"{cfg_note}。数据目录存放凭据和日志；缓存与临时下载位于配置目录 Cache，"
                       f"保存内容位于配置目录 Storage。数据目录可改到任意可写路径，"
                       f"默认 {paths.default_data_root()}；修改后会搬运已有凭据并重启生效。")
        hint2.setProperty("role", "hint")
        hint2.setWordWrap(True)
        c2.addWidget(hint2)
        lay.addWidget(g2)

        lay.addStretch(1)
        return w

    def _pick_storage(self):
        from clipsync_win import paths

        start = self.ed_storage.text().strip() or paths.default_data_root()
        path = QFileDialog.getExistingDirectory(self, "选择数据目录", start)
        if path:
            self.ed_storage.setText(path)

    # ---------------------------------------------------------------- 高级
    def _advanced_tab(self):
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(4, 10, 4, 4)
        lay.setSpacing(10)

        g = QGroupBox("快捷键")
        f = QVBoxLayout(g)
        f.setContentsMargins(12, 8, 12, 8)
        f.setSpacing(8)
        self.ed_hotkey = HotkeyEdit(self.settings.hotkey)
        self.ed_hotkey.setFixedWidth(self.FIELD_W)
        f.addLayout(self._row("手动上传热键", self.ed_hotkey))
        hint_key = QLabel("点进输入框直接按下组合键即可录入（必须带 Ctrl / Alt / Shift / Win 之一）；"
                          "按 Backspace 清空 = 关闭热键。与其它程序冲突时保存后会提示。")
        if getattr(sys, "_clipsync_dev", False):
            self.ed_hotkey.setEnabled(False)
            hint_key.setText("开发版为避免影响正式版，不支持注册全局热键。")
        hint_key.setProperty("role", "hint")
        hint_key.setWordWrap(True)
        f.addWidget(hint_key)
        lay.addWidget(g)

        # ---- 账号：未登录时整组不可点（点了也只会弹登录框，不如直接灰掉）
        g2 = QGroupBox("账号")
        f2 = QVBoxLayout(g2)
        f2.setContentsMargins(12, 8, 12, 8)
        f2.setSpacing(8)
        self.b_pwd = QPushButton("修改密码")
        self.b_pwd.clicked.connect(self._change_password)
        self.b_dev = QPushButton("登录设备 / 撤销")
        self.b_dev.clicked.connect(self._devices)
        self.b_logout = QPushButton("退出登录")
        self.b_logout.clicked.connect(self._logout)
        for b in (self.b_pwd, self.b_dev, self.b_logout):
            b.setFixedHeight(28)
            b.setStyleSheet("QPushButton:disabled { color: #666666; background: #FAFAFA; }")
        # 三个按钮横排一行：竖着堆三行会留一大片空白，看着很空
        row_acc = QHBoxLayout()
        self.account_buttons_layout = row_acc
        row_acc.setContentsMargins(0, 0, 0, 0)
        row_acc.setSpacing(8)
        for b in (self.b_pwd, self.b_dev, self.b_logout):
            b.setMinimumWidth(max(b.sizeHint().width(), b.fontMetrics().horizontalAdvance(b.text()) + 30))
            row_acc.addWidget(b, 1)
        f2.addLayout(row_acc)
        self.lbl_account_state = QLabel("")
        self.lbl_account_state.setProperty("role", "hint")
        self.lbl_account_state.setWordWrap(True)
        f2.addWidget(self.lbl_account_state)
        lay.addWidget(g2)
        self._sync_account_buttons()

        # ---- 维护
        g3 = QGroupBox("维护")
        f3 = QVBoxLayout(g3)
        f3.setContentsMargins(12, 8, 12, 8)
        f3.setSpacing(8)
        b_logs = QPushButton("打开日志目录")
        b_logs.clicked.connect(self._logs)
        b_logs.setFixedHeight(28)
        row_logs = QHBoxLayout()
        row_logs.setContentsMargins(0, 0, 0, 0)
        row_logs.addWidget(b_logs)
        row_logs.addStretch(1)
        f3.addLayout(row_logs)
        lay.addWidget(g3)

        lay.addStretch(1)
        return w

    def _logged_in(self) -> bool:
        return getattr(self.controller, "client", None) is not None

    def _sync_account_buttons(self):
        """账号类按钮只在已登录时可用（没登录点进去只会弹登录框，看着像 bug）。"""
        on = self._logged_in()
        for b in (self.b_pwd, self.b_dev, self.b_logout):
            b.setEnabled(on)
        self.lbl_account_state.setText("" if on else "当前未登录：请先关闭设置，在主窗口登录后使用账号功能。")

    def _need_login(self) -> bool:
        if self._logged_in():
            return True
        dialog.info(self, "还没登录",
                    "这些操作要先登录服务器。请先到「服务器」页登录，再回来操作。")
        return False

    def _logs(self):
        self.controller.open_logs(parent=self)

    def _change_password(self):
        """改密码是表单型交互 → 走自绘的带表单对话框（规范 §七.2 宽度 640）。"""
        if not self._need_login():
            return
        values = dialog.form(self, "修改密码", [
            ("当前密码", "", True),
            ("新密码", "", True),
            ("确认新密码", "", True),
        ], ok_text="修改密码")
        if not values:
            return
        old = values["当前密码"]
        new = values["新密码"]
        if not new:
            dialog.error(self, "新密码不能为空", "请填写新密码后再修改。")
            return
        if new != values["确认新密码"]:
            dialog.error(self, "两次输入的新密码不一致",
                         "请把「确认新密码」改成和「新密码」一样的。")
            return
        self.controller.change_password(old, new, parent=self)

    def _devices(self):
        if not self._need_login():
            return
        self.controller.show_devices(self)

    def _logout(self):
        if not dialog.confirm(self, "退出登录",
                              "本机保存的令牌与密钥会被清除，之后要重新登录才能继续同步。\n"
                              "服务器上的内容不受影响。", "退出登录"):
            return
        self.controller.logout(parent=self)
        self._sync_account_buttons()

    # ---------------------------------------------------------------- 保存
    def accept(self):
        from clipsync_win import hotkey, registry

        # 热键先校验：写进设置之前就得是 parse_combo 认识的写法，
        # 否则 apply_settings 注册失败，用户只会在状态栏看到一句「热键未启用」
        hk = self.ed_hotkey.value()
        if hk:
            try:
                hotkey.parse_combo(hk)
            except ValueError as e:
                dialog.error(self, "这个热键用不了",
                             f"{e}\n\n请点进输入框重新按一次组合键（例如 Ctrl+Alt+V）。")
                return

        running = self.controller.settings
        if (getattr(sys, "_clipsync_dev", False)
                and ((self.cb_auto.isChecked() and not running.auto_upload)
                     or (self.cb_auto_sync.isChecked() and not running.auto_sync))
                and not dialog.confirm(self, "开发版同步风险", "自动上传会修改共享服务器的数据；自动接收会覆盖系统剪贴板，影响正式版和其他程序。设置会在下次启动后继续生效。", "仍要开启")):
            return
        if self._server_state(running) != self._server_baseline:
            dialog.error(self, "服务器设置已变化", "其他操作已更改服务器配置，请取消并重新打开设置。")
            return
        previous_profile = copy.deepcopy(running.current())
        s = copy.deepcopy(running)
        s.profiles = copy.deepcopy(self.settings.profiles)
        s.active = self.settings.active
        for profile in s.profiles:
            for current in running.profiles:
                if profile.key() == current.key():
                    profile.server_version = current.server_version
                    break
        s.auto_upload = self.cb_auto.isChecked()
        s.auto_sync = self.cb_auto_sync.isChecked()
        s.auto_history_sync = self.cb_history_sync.isChecked()
        s.history_sync_interval_seconds = self.sp_history_interval.value()
        s.auto_sync_interval_seconds = self.sp_sync_interval.value()
        s.auto_upload_text = self.cb_auto_text.isChecked()
        s.auto_upload_image = self.cb_auto_image.isChecked()
        s.auto_upload_file = self.cb_auto_file.isChecked()
        s.auto_max_bytes = self.sp_auto_max.value() * 1024 * 1024
        s.auto_debounce_ms = self.sp_debounce.value()
        s.default_ttl = self.sp_ttl.value()
        s.thumbnails = self.cb_thumb.isChecked()
        s.mask_text_preview = self.cb_mask.isChecked()
        s.history_limit = self.sp_history.value()
        s.latency_refresh_seconds = self.sp_latency.value()
        s.hotkey = hk
        s.minimize_to_tray = self.cb_minimize.isChecked()
        s.start_mode = self.cmb_start_mode.currentData() or "silent"

        s.start_with_windows = self.cb_autostart.isChecked()
        try:
            s.save(self.controller.settings_path)
        except Exception as exc:
            dialog.error(self, "保存设置失败", f"{exc}\n设置未应用，请检查后重试。")
            return
        running.__dict__.update(s.__dict__)
        if self.controller._profile_sig(previous_profile) != self.controller._profile_sig(running.current()):
            self.controller._rebind_client()
        autostart_result = self.controller.apply_settings()
        if autostart_result == "failed" or registry.is_autostart_enabled() != s.start_with_windows:
            dialog.error(self, "开机自启动设置未生效",
                         "注册表写入失败，其他设置已保存。配置保留期望状态，启动时会重试；请检查权限。")

        # 存储位置：变了就搬运凭据并提示重启
        storage_changed = self.controller.change_storage_root(self.ed_storage.text().strip())

        super().accept()

        if storage_changed:
            if dialog.confirm(self.parent(), "数据目录已更改",
                              "新的数据目录已保存，登录凭据也已搬运。\n\n"
                              "需要重启程序才能完全生效，现在重启吗？",
                              "重启"):
                self.controller.restart_app()
            else:
                self.controller.flash("数据目录已更改，重启后生效")


# --------------------------------------------------------------------------- 主窗口
class HistoryWindow(QMainWindow):
    """一页式主窗口：菜单栏 + 内容区 + 状态栏（规范 §二）。"""

    COLS = ["类型", "内容预览", "复制", "大小", "时间", "剩余有效期"]
    COLUMN_MIN_WIDTHS = (78, 180, 54, 90, 130, 120)

    def __init__(self, controller):
        super().__init__()
        self.controller = controller
        self.setWindowTitle(f"{APP_NAME} {version_string()}")   # 标题 = 程序名 + 版本号
        # 规范 §二：主窗口默认 1280×820，最小 1120×700
        self.resize(1280, 820)
        self.setMinimumSize(1120, 700)
        self.items: List = []
        self.previews: Dict[str, Optional[Preview]] = {}
        # 列排序：None = 保持服务端给的顺序（按时间倒序）；点表头切换升降序
        self._sort_col: Optional[int] = None
        self._sort_desc = False
        self._raw_items: List = []
        self._raw_previews: Dict[str, Optional[Preview]] = {}
        #: 列表内容的对齐方式：left / center / right（标题栏三个按钮切换）
        self._align = "center"

        self._build_menu()

        central = QWidget()
        outer = QVBoxLayout(central)
        outer.setContentsMargins(12, 10, 12, 8)
        outer.setSpacing(8)
        self._cache_confirming = False
        self._history_confirming = False
        self._history_pending_item = None
        self._history_selection_changed = False
        self._history_rows_generation = 0
        self._selection_generation = 0
        self._selected_id_snapshot = frozenset()
        root = QHBoxLayout()
        root.setSpacing(12)
        root.addWidget(self._build_list_card(), 1)
        root.addWidget(self._build_side_panel(), 0)
        outer.addLayout(root, 1)
        self.setCentralWidget(central)

        self._build_status()

        # 双击「内容预览」打开浮层，盖住整个窗口
        self.overlay = PreviewOverlay(self)
        # 预览请求可在选择变化时取消
        self._preview_id = None
        self._preview_timer = QTimer(self)
        self._preview_timer.setSingleShot(True)
        self._preview_timer.timeout.connect(self._open_preview)

    def resizeEvent(self, event):                    # noqa: N802 - Qt 命名
        super().resizeEvent(event)
        if getattr(self, "overlay", None) is not None and self.overlay.isVisible():
            self.overlay.setGeometry(self.rect())

    def eventFilter(self, watched, event):                    # noqa: N802 - Qt 命名
        if watched is self.table.viewport() and event.type() == QEvent.Type.Resize:
            QTimer.singleShot(0, self._fit_history_columns)
        return super().eventFilter(watched, event)

    def _fit_history_columns(self):
        if self._history_columns_customized:
            return
        widths = list(self.COLUMN_MIN_WIDTHS)
        widths[1] += max(0, self.table.viewport().width() - sum(widths))
        self._fitting_history_columns = True
        try:
            for col, width in enumerate(widths):
                self.table.horizontalHeader().resizeSection(col, width)
        finally:
            self._fitting_history_columns = False

    def _history_column_resized(self, col, old_width, new_width):
        if self._fitting_history_columns:
            return
        self._history_columns_customized = True
        minimum = self.COLUMN_MIN_WIDTHS[col]
        if new_width < minimum:
            self.table.horizontalHeader().resizeSection(col, minimum)

    def request_cache_confirmation(self, callback):
        if self._cache_confirming:
            return
        if not self.isVisible() or self.isMinimized():
            self.controller.show_window()
        self._cache_confirming = True
        try:
            if dialog.confirm(self, "清除缓存",
                              "缓存和临时文件将被删除，剪贴板当前引用的文件会保留。",
                              "清除", danger=True):
                callback()
        finally:
            self._cache_confirming = False

    def request_history_confirmation(self, callback, item_id=None):
        if self._history_confirming:
            return
        if not self.isVisible() or self.isMinimized():
            self.controller.show_window()
        self._history_confirming = True
        self._history_pending_item = item_id
        self._history_selection_changed = False
        try:
            deleting = item_id is not None
            rows_generation = self._history_rows_generation
            accepted = dialog.confirm(
                self, "删除选中内容" if deleting else "清空全部历史",
                "服务端上的密文会立即销毁，无法恢复。" if deleting
                else "服务器上的全部历史都会被清空，不限于当前可见列表，且无法恢复。",
                "删除" if deleting else "清空", danger=True)
            if accepted:
                if deleting and (rows_generation != self._history_rows_generation
                                 or self._history_selection_changed
                                 or (set(item_id) != set(self.selected_ids()) if isinstance(item_id, tuple)
                                     else item_id != self.selected_id())):
                    self.controller.flash("列表或选择已变化，删除已取消，请重新选择后重试。", level="warn")
                else:
                    callback()
        finally:
            self._history_confirming = False
            self._history_pending_item = None

    # ------------------------------------------------------------------ 菜单
    def _build_menu(self):
        self.menu_builder = MenuBuilder(self, self.run_item)
        self.setMenuBar(self.menu_builder.build())

    def run_item(self, item: menu.Item):
        """所有菜单项走同一个分发器（规范 §五.5）。"""
        if item.group:
            on = self.menu_builder.is_checked(item.command)
            self.menu_builder.set_check(item.group, item.value, on)
            self.controller.on_menu_check(item.group, on)
            return

        dispatch = {
            menu.SHOW_WINDOW: self.controller.show_window,
            menu.UPLOAD_CLIP: self.controller.upload_clipboard_manual,
            menu.UPLOAD_FILE: self.controller.upload_file_dialog,
            menu.REFRESH: self.controller.refresh,
            menu.FETCH: self.controller.fetch_selected,
            menu.SAVE_AS: self.controller.save_selected,
            menu.DELETE: self.controller.delete_selected,
            menu.CLEAR_ALL: self.controller.clear_all,
            menu.ACCOUNT: self.controller.open_login,
            menu.SETTINGS: self.controller.open_settings,
            menu.OPEN_CONFIG: self.controller.open_config_dir,
            menu.OPEN_DATA: self.controller.open_data_dir,
            menu.OPEN_LOGS: self.controller.open_logs,
            menu.CLEAR_CACHE: self.controller.clear_cache,
            menu.ABOUT: self.controller.open_about,
            menu.COPY_EMAIL: self.controller.copy_email,
            menu.QUIT: self.controller.quit,
        }
        fn = dispatch.get(item.command)
        if fn:
            fn()

    def sync_checks(self, auto_upload: bool, thumbnails: bool, minimize_to_tray: bool):
        """内容区 / 设置变化后回填菜单勾号（规范 §五.4 双向同步）。

        菜单栏与托盘菜单是同一状态的两个视图，两处一起刷。
        """
        for builder in (self.menu_builder, getattr(self.controller, "tray_builder", None)):
            # isinstance 挡掉测试桩：stub 控制器的任意属性都是 lambda
            if not isinstance(builder, MenuBuilder):
                continue
            builder.set_check("auto", "on", auto_upload)
            builder.set_check("history-sync", "on", bool(getattr(self.controller.settings, "auto_history_sync", True)))
            builder.set_check("thumb", "on", thumbnails)
            builder.set_check("tray", "on", minimize_to_tray)
    # ------------------------------------------------------------------ 内容区
    def _build_list_card(self) -> QWidget:
        card = QFrame()
        card.setProperty("role", "card")
        lay = QVBoxLayout(card)
        lay.setContentsMargins(14, 12, 14, 12)
        lay.setSpacing(8)

        head = QHBoxLayout()
        title = QLabel("剪贴板历史")
        title.setProperty("role", "title")
        self.lbl_count = QLabel("")
        self.lbl_count.setProperty("role", "hint")
        head.addWidget(title)
        head.addSpacing(8)
        head.addWidget(self.lbl_count)
        head.addSpacing(14)
        self.btn_refresh = QPushButton()
        self.btn_refresh.setProperty("role", "icon")
        self.btn_refresh.setFixedSize(26, 26)
        self.btn_refresh.setIcon(icons.icon("refresh", INK, 16))
        self.btn_refresh.setToolTip("刷新历史")
        self.btn_refresh.clicked.connect(lambda _checked=False: self.controller.refresh())
        head.addWidget(self.btn_refresh)
        head.addWidget(self._build_align_group())
        head.addStretch(1)
        self.lbl_hint = QLabel("双击内容查看预览；使用 Ctrl 或 Shift 多选")
        self.lbl_hint.setProperty("role", "hint")
        head.addWidget(self.lbl_hint)
        lay.addLayout(head)

        self.table = QTableWidget(0, len(self.COLS))
        self.table.setHorizontalHeaderLabels(self.COLS)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setShowGrid(True)
        self.table.setGridStyle(Qt.PenStyle.SolidLine)
        self.table.setStyleSheet(f"QTableWidget {{ gridline-color: {LINE}; }}")
        self.table.verticalHeader().setVisible(False)
        self.table.setAlternatingRowColors(False)
        # 图标列只给「类型」用（类型块 20px）；图片缩略图不走图标，由 PreviewDelegate 画
        self.table.setIconSize(QSize(16, 16))
        self.table.setItemDelegateForColumn(1, PreviewDelegate(self.table))
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self._history_columns_customized = False
        self._fitting_history_columns = False
        hh.sectionResized.connect(self._history_column_resized)
        self.table.viewport().installEventFilter(self)
        self._fit_history_columns()
        self.table.verticalHeader().setDefaultSectionSize(38)
        self.table.cellDoubleClicked.connect(self._on_cell_double_clicked)
        self.table.itemSelectionChanged.connect(self._on_selection)
        # 排序自己做：数据在 self._raw_items 里，QTableWidget 的内置排序只会挪格子，
        # 选中态、缩略图角色都会错位
        hh.setSectionsClickable(True)
        hh.sectionClicked.connect(self._on_header_clicked)
        lay.addWidget(self.table, 1)
        return card

    #: 对齐值 → Qt 对齐标志
    _ALIGN_FLAGS = {
        "left": Qt.AlignmentFlag.AlignLeft,
        "center": Qt.AlignmentFlag.AlignCenter,
        "right": Qt.AlignmentFlag.AlignRight,
    }

    def _build_align_group(self) -> QWidget:
        """标题栏的对齐切换：靠左 / 居中 / 靠右。

        三个小方块既省地方，又能一眼看出当前是哪种对齐。
        """
        box = QWidget()
        lay = QHBoxLayout(box)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(2)
        self.align_group = QButtonGroup(self)
        self.align_group.setExclusive(True)
        for value, icon_name, tip in (
            ("left", "align-left", "列表内容靠左显示"),
            ("center", "align-center", "列表内容居中显示"),
            ("right", "align-right", "列表内容靠右显示"),
        ):
            btn = QPushButton()
            btn.setProperty("role", "segment")
            btn.setCheckable(True)
            btn.setFixedSize(30, 24)
            btn.setIcon(icons.icon(icon_name, BODY, 16))
            btn.setIconSize(QSize(16, 16))
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setToolTip(tip)
            btn.clicked.connect(lambda _=False, v=value: self.set_content_align(v))
            self.align_group.addButton(btn)
            lay.addWidget(btn)
            setattr(self, f"_align_btn_{value}", btn)
        getattr(self, f"_align_btn_{self._align}").setChecked(True)
        return box

    def set_content_align(self, value: str):
        """切换列表内容的对齐方式（左 / 中 / 右），立即重画。"""
        if value not in self._ALIGN_FLAGS:
            return
        self._align = value
        btn = getattr(self, f"_align_btn_{value}", None)
        if btn is not None and not btn.isChecked():
            btn.setChecked(True)
        self._render_rows()

    # ------------------------------------------------------------------ 预览
    def _on_cell_double_clicked(self, row: int, col: int):
        """双击内容列查看文本或图片，其它列只选择。"""
        if col != 1 or not 0 <= row < len(self.items):
            return
        self.controller.cancel_preview()
        self._preview_id = self.items[row].id
        self._open_preview()

    def _open_preview(self):
        item_id = self._preview_id
        if not any(item.id == item_id for item in self.items):
            return
        pv = self.previews.get(item_id)
        kind = display_kind(pv.kind, pv.name, pv.mime) if pv else KIND_FILE
        if kind not in (KIND_TEXT, KIND_IMAGE):
            return
        self.controller.preview_item(item_id, kind)

    def _build_side_panel(self) -> QWidget:
        panel = QWidget()
        panel.setFixedWidth(296)
        lay = QVBoxLayout(panel)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(12)

        # ---- 连接状态卡片
        info = QFrame()
        info.setProperty("role", "card")
        f = QVBoxLayout(info)
        f.setContentsMargins(14, 12, 14, 12)
        f.setSpacing(6)
        lbl = QLabel("连接")
        lbl.setProperty("role", "title")
        f.addWidget(lbl)
        self.lbl_server = QLabel("未连接")
        self.lbl_server.setWordWrap(True)
        self.lbl_account = QLabel("")
        self.lbl_account.setProperty("role", "muted")
        self.lbl_quota = QLabel("")
        self.lbl_quota.setProperty("role", "muted")
        self.lbl_version = QLabel("")
        self.lbl_version.setProperty("role", "hint")
        f.addWidget(self.lbl_server)
        f.addWidget(self.lbl_account)
        f.addWidget(self.lbl_quota)
        f.addWidget(self.lbl_version)

        # ---- 延迟：手动刷新按钮在前，数据在后（用户要求「数据前加刷新按钮」）
        row_lat = QHBoxLayout()
        row_lat.setContentsMargins(0, 0, 0, 0)
        row_lat.setSpacing(6)
        self.btn_latency = QPushButton()
        self.btn_latency.setProperty("role", "icon")
        self.btn_latency.setFixedSize(22, 22)
        self.btn_latency.setIcon(icons.icon("refresh", INK, 14))
        self.btn_latency.setIconSize(QSize(14, 14))
        self.btn_latency.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_latency.setToolTip("立即测一次延迟（默认按设置里的间隔自动刷新）")
        self.btn_latency.clicked.connect(lambda: self.controller.refresh_latency(manual=True))
        self.lbl_latency = QLabel("")
        self.lbl_latency.setProperty("role", "muted")
        self.lbl_latency.setToolTip("服务端往返延迟：连打三次取最快的一次，已排除 TLS 握手")
        row_lat.addWidget(self.btn_latency)
        row_lat.addWidget(self.lbl_latency, 1)
        f.addLayout(row_lat)

        self.btn_account = QPushButton("登录")
        self.btn_account.setProperty("role", "compact")
        self.btn_account.setToolTip("登录这台服务器")
        self.btn_account.clicked.connect(lambda: self.controller.open_login())

        self.btn_switch = QPushButton("切换服务器")
        self.btn_switch.setProperty("role", "compact")
        self.btn_switch.setToolTip("在已保存的服务器配置之间切换")
        self.btn_switch.clicked.connect(self._show_switch_menu)

        self.btn_server = QPushButton("服务器设置")
        self.btn_server.setProperty("role", "compact")
        self.btn_server.setToolTip("新增 / 编辑 / 删除服务器配置、测试连接")
        self.btn_server.clicked.connect(lambda: self.controller.open_settings(0))

        row_btns = QHBoxLayout()
        row_btns.setContentsMargins(0, 0, 0, 0)
        row_btns.setSpacing(8)
        for b in (self.btn_account, self.btn_switch, self.btn_server):
            row_btns.addWidget(b)
        f.addLayout(row_btns)
        lay.addWidget(info)

        # ---- 操作卡片
        act = QFrame()
        act.setProperty("role", "card")
        a = QVBoxLayout(act)
        a.setContentsMargins(14, 12, 14, 12)
        a.setSpacing(8)
        lbl2 = QLabel("操作")
        lbl2.setProperty("role", "title")
        a.addWidget(lbl2)

        row = QHBoxLayout()
        self.btn_upload = QPushButton("上传剪贴板")
        self.btn_upload.setIcon(icons.icon("upload", INK, 14))
        self.btn_upload.clicked.connect(self.controller.upload_clipboard_manual)
        self.btn_file = QPushButton("上传文件")
        self.btn_file.setIcon(icons.icon("file", INK, 14))
        self.btn_file.clicked.connect(self.controller.upload_file_dialog)
        row.addWidget(self.btn_upload)
        row.addWidget(self.btn_file)
        a.addLayout(row)

        for buttons in (
            (("btn_save_as", "另存为", "save-as", self.controller.save_selected),
             ("btn_batch_save_as", "批量另存为", "save-as", self.controller.save_selected_batch)),
            (("btn_save", "保存", "download", self.controller.save_to_storage),
             ("btn_batch_save", "批量保存", "download", self.controller.save_batch_to_storage)),
            (("btn_delete", "删除", "trash", self.controller.delete_one),
             ("btn_batch_delete", "批量删除", "trash", self.controller.delete_batch)),
            (("btn_extend_day", "延长24小时", "refresh", lambda: self.controller.extend_selected(86400)),
             ("btn_extend_week", "延长7天", "refresh", lambda: self.controller.extend_selected(604800))),
        ):
            row = QHBoxLayout()
            for name, text, icon_name, slot in buttons:
                button = QPushButton(text)
                button.setIcon(icons.icon(icon_name, INK, 14))
                button.clicked.connect(lambda _checked=False, action=slot: action())
                setattr(self, name, button)
                row.addWidget(button)
            a.addLayout(row)
        self.btn_storage = QPushButton("打开存储目录")
        self.btn_storage.setIcon(icons.icon("folder", INK, 14))
        self.btn_storage.clicked.connect(self.controller.open_storage_dir)
        a.addWidget(self.btn_storage)
        lay.addWidget(act)

        lay.addStretch(1)
        self._set_actions_enabled(False)
        return panel

    def _set_actions_enabled(self, on: bool):
        count = len(self.selected_ids()) if on else 0
        for name in ("btn_save_as", "btn_save", "btn_delete", "btn_extend_day", "btn_extend_week"):
            if hasattr(self, name):
                getattr(self, name).setEnabled(count == 1)
        for name in ("btn_batch_save_as", "btn_batch_save", "btn_batch_delete"):
            if hasattr(self, name):
                getattr(self, name).setEnabled(count >= 2)

    def _on_selection(self):
        current = frozenset(self.selected_ids())
        if current != self._selected_id_snapshot:
            self._selection_generation += 1
            self._selected_id_snapshot = current
            if getattr(self, "_preview_timer", None) is not None:
                self.controller.cancel_preview()
        selected = self.selected_id()
        timer = getattr(self, "_preview_timer", None)
        if current != getattr(self, "_preview_selection", current) and timer is not None and timer.isActive():
            timer.stop()
        self._preview_selection = current
        pending = self._history_pending_item
        if pending is not None and (set(self.selected_ids()) != set(pending) if isinstance(pending, tuple)
                                    else selected != pending):
            self._history_selection_changed = True
        self._set_actions_enabled(selected is not None)

    def _build_status(self):
        bar = QStatusBar()
        bar.setSizeGripEnabled(False)
        bar.setFixedHeight(26)          # 规范 §二：状态栏 26px
        self.lbl_phase = QLabel("待命")
        self.lbl_phase.setContentsMargins(12, 0, 0, 0)
        self.lbl_params = QLabel("")
        self.lbl_params.setProperty("role", "muted")
        self.lbl_params.setContentsMargins(0, 0, 12, 0)
        bar.addWidget(self.lbl_phase, 1)
        bar.addPermanentWidget(self.lbl_params)
        self.setStatusBar(bar)

    # ------------------------------------------------------------------ 渲染
    #: 类型列的排序顺序：按「文本 → 图片 → 文件」排，比按拼音/字母更符合找东西的直觉
    KIND_ORDER = {KIND_TEXT: 0, KIND_IMAGE: 1, KIND_VIDEO: 2, KIND_FILE: 3}

    def set_rows(self, items, previews):
        items = list(items)
        if items == self._raw_items and previews == self._raw_previews:
            for row, item in enumerate(self.items):
                cell = self.table.item(row, 5)
                if cell is not None:
                    cell.setText(human_remain(item.remain_seconds()))
            return
        self._history_rows_generation += 1
        self._raw_items = items
        self._raw_previews = previews
        self._render_rows()

    def _sort_key(self, it, col: int):
        if col == 0:
            pv = self._raw_previews.get(it.id)
            return self.KIND_ORDER.get(display_kind(pv.kind, pv.name, pv.mime) if pv else KIND_FILE, 9)
        if col == 3:
            return it.size
        if col == 4:
            return it.created_at
        if col == 5:
            return it.expires_at
        return 0

    def _on_header_clicked(self, col: int):
        """点表头按该列排序，再点一次反向。

        「内容预览」和「复制」列不参与排序。
        """
        if col in (1, 2):
            return
        if self._sort_col == col:
            self._sort_desc = not self._sort_desc
        else:
            self._sort_col, self._sort_desc = col, False
        self._render_rows()

    def _render_rows(self):
        items = list(self._raw_items)
        if self._sort_col is not None:
            items.sort(key=lambda it: self._sort_key(it, self._sort_col),
                       reverse=self._sort_desc)
        keep = set(self.selected_ids())
        previews = self._raw_previews
        self.items = items
        self.previews = previews
        # 设置里可能关掉了遮罩；测试桩的 settings 没有这个字段，默认按「遮」
        mask = bool(getattr(self.controller.settings, "mask_text_preview", True))
        flag = self._ALIGN_FLAGS.get(self._align, Qt.AlignmentFlag.AlignCenter)
        self.table.blockSignals(True)
        self.table.setRowCount(len(items))
        for r, it in enumerate(items):
            pv = previews.get(it.id)
            kind = display_kind(pv.kind, pv.name, pv.mime) if pv else KIND_FILE

            def cell(text):
                w = QTableWidgetItem(text)
                w.setData(Qt.ItemDataRole.UserRole, it.id)
                w.setTextAlignment(flag)
                w.setData(ALIGN_ROLE, int(flag.value))   # 缩略图自绘时要读
                return w

            # 类型：图标 + 文字（图标在类型前面，不再单独占一列）
            type_item = cell(KIND_LABEL.get(kind, "文件"))
            type_item.setIcon(icons.icon({KIND_TEXT: "text", KIND_IMAGE: "image", KIND_VIDEO: "video", KIND_FILE: "file"}.get(kind, "file"), INK, 16))
            self.table.setItem(r, 0, type_item)

            caption, tip, thumb = preview_cell(pv, kind, mask)
            prev_item = cell(caption)
            prev_item.setToolTip(tip)
            if thumb is not None:
                prev_item.setData(THUMB_ROLE, thumb)
                self.table.setRowHeight(r, 48)      # 给缩略图留出高度
            else:
                self.table.setRowHeight(r, 38)
            self.table.setItem(r, 1, prev_item)

            copy_button = QPushButton()
            copy_button.setProperty("role", "icon")
            copy_button.setIcon(icons.icon("copy", INK, 16))
            copy_button.setToolTip("复制到剪贴板")
            copy_button.clicked.connect(lambda _checked=False, item_id=it.id: self.controller.fetch_item(item_id))
            self.table.setCellWidget(r, 2, copy_button)
            self.table.setItem(r, 3, cell(human_size(it.size)))
            self.table.setItem(r, 4, cell(fmt_time(it.created_at)))
            self.table.setItem(r, 5, cell(human_remain(it.remain_seconds())))

        self.lbl_count.setText(f"{len(items)} 条" if items else "")
        hh = self.table.horizontalHeader()
        # 表头固定居中，不跟对齐按钮走：三个按钮只管下面的数据行
        hh.setDefaultAlignment(Qt.AlignmentFlag.AlignCenter | Qt.AlignmentFlag.AlignVCenter)
        hh.setSortIndicatorShown(self._sort_col is not None)
        if self._sort_col is not None:
            hh.setSortIndicator(
                self._sort_col,
                Qt.SortOrder.DescendingOrder if self._sort_desc else Qt.SortOrder.AscendingOrder)
        self.table.clearSelection()
        for r, it in enumerate(items):
            if it.id in keep:
                self.table.selectionModel().select(
                    self.table.model().index(r, 0),
                    QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows)
        self.table.blockSignals(False)
        self._on_selection()

    def selected_ids(self):
        return [self.items[index.row()].id for index in self.table.selectionModel().selectedRows()
                if 0 <= index.row() < len(self.items)]

    def selected_id(self) -> Optional[str]:
        ids = self.selected_ids()
        return ids[0] if ids else None

    # ------------------------------------------------------------------ 状态
    def set_phase(self, text: str, error: bool = False):
        """状态栏左侧：当前阶段 / 正在做什么（规范 §六）。

        error=True 时用语义色标红（规范 §七.4「错误怎么报」：
        写 error.log + 状态栏红字 + 自绘错误框）。
        """
        self.lbl_phase.setText(text)
        self.lbl_phase.setProperty("role", "error" if error else "")
        self.lbl_phase.style().unpolish(self.lbl_phase)
        self.lbl_phase.style().polish(self.lbl_phase)

    def set_status(self, text: str):
        """兼容旧调用：状态信息统一落到左侧阶段位。"""
        self.set_phase(text)

    def set_params(self, text: str):
        """状态栏右侧：当前生效的运行参数。"""
        self.lbl_params.setText(text)

    def set_connection(self, server: str, account: str, quota: str = ""):
        self.lbl_server.setText(server or "未连接")
        self.lbl_server.setProperty("role", "strong" if server else "muted")
        self.lbl_server.style().unpolish(self.lbl_server)
        self.lbl_server.style().polish(self.lbl_server)
        self.lbl_account.setText(account)
        self.lbl_quota.setText(quota)

    def set_server_version(self, version: str, protocol: int = 0):
        """服务端自报的版本号（登录 / 测试连接时取到）。

        服务端和客户端各走一条版本线（客户端 1.x、服务端 0.x），数字不同是正常的；
        真正决定能不能通的是协议号，所以两个都显示出来。
        """
        if not version:
            self.lbl_version.setText("")
            return
        text = f"服务端 v{version}"
        if protocol:
            text += f" · 协议 v{protocol}"
        self.lbl_version.setText(text)

    def set_latency(self, ms: Optional[float] = None, *, error: str = "",
                    pending: bool = False):
        """连接卡片上的真实延迟（毫秒）。

        pending 时显示「检测中」并禁用刷新按钮，避免连点堆一串探测线程。
        超过 300ms 用警示色 —— 这个量级已经开始影响「取回并复制」的手感了。
        """
        if not hasattr(self, "lbl_latency"):
            return
        if pending:
            # 三种状态都用同一字号（muted 12px）—— 用 hint 会变成 11px，
            # 探测开始/结束各换一次字号，卡片高度跟着变，整个窗口看着在抖
            text, role = "延迟 检测中…", "muted"
        elif error:
            text, role = f"延迟 {error}", "warn"
        elif ms is None:
            text, role = "", "muted"
        else:
            text, role = f"延迟 {fmt_latency(ms)}", ("warn" if ms >= 300 else "muted")
        self.lbl_latency.setText(text)
        self.lbl_latency.setProperty("role", role)
        self.lbl_latency.style().unpolish(self.lbl_latency)
        self.lbl_latency.style().polish(self.lbl_latency)
        if hasattr(self, "btn_latency"):
            self.btn_latency.setEnabled(not pending)

    def set_logged_in(self, on: bool):
        """登录态决定第一个按钮的语义：未登录是「登录」，已登录是「重新登录」。"""
        if not hasattr(self, "btn_account"):
            return
        self.btn_account.setText("重新登录" if on else "登录")
        self.btn_account.setToolTip(
            "用另一份密码重新登录（换账号先退出登录）" if on else "登录这台服务器")

    def _show_switch_menu(self):
        """「切换服务器」按钮：弹出已保存的配置列表（切换必须有个选择动作）。

        ● 标当前生效的那套；有保存的令牌就直接恢复会话，没有才走登录。
        """
        s = self.controller.settings
        screen = self.screen() or QApplication.primaryScreen()
        bounds = self.frameGeometry().intersected(screen.availableGeometry()) if screen else self.frameGeometry()
        profiles = list(getattr(s, "profiles", []) or [])
        active = int(getattr(s, "active", 0) or 0)
        row_height = self.fontMetrics().height() + 20
        page_size = min(len(profiles) or 1, max(1, bounds.height() // row_height - 4))
        start = 0
        while True:
            m = Menu(self)
            m.setToolTipsVisible(True)
            profile_actions = {}
            for i in range(start, min(start + page_size, len(profiles))):
                p = profiles[i]
                label = f"{p.name}　{p.url or '未配置'}"
                act = m.addAction(label)
                act.setToolTip(f"<p>{html.escape(label)}</p>")
                act.setCheckable(True)
                act.setChecked(i == active)
                act.setIcon(icons.blank(16))
                profile_actions[act] = i
            if not profiles:
                m.addAction("（还没有服务器配置）").setEnabled(False)
            previous = m.addAction("上一页") if start else None
            following = m.addAction("下一页") if start + page_size < len(profiles) else None
            m.addSeparator()
            settings_action = m.addAction(icons.icon("settings", INK, 16), "服务器设置")
            m.setFixedWidth(max(1, min(m.sizeHint().width(), 420, bounds.width())))
            hint = m.sizeHint()
            if hint.height() > bounds.height() and page_size > 1:
                page_size = max(1, page_size // 2)
                start = 0
                m.deleteLater()
                continue
            point = self.btn_switch.mapToGlobal(QPoint(0, self.btn_switch.height()))
            x = max(bounds.left(), min(point.x(), bounds.right() - m.width() + 1))
            y = max(bounds.top(), min(point.y(), bounds.bottom() - hint.height() + 1))
            selected = m.exec(QPoint(x, y))
            if selected is previous and previous is not None:
                start = max(0, start - page_size)
            elif selected is following and following is not None:
                start += page_size
            else:
                index = profile_actions.get(selected)
                is_settings = selected is settings_action
                m.deleteLater()
                if index is not None:
                    self.controller.switch_profile(index)
                elif is_settings:
                    self.controller.open_settings(0)
                break
            m.deleteLater()

    def sync_auto_state(self, on: bool):
        self.sync_checks(on, self.controller.settings.thumbnails,
                         self.controller.settings.minimize_to_tray)

    def sync_startup_state(self, on: bool, mode: str = "silent"):
        # 开机自启状态在设置页与托盘菜单里，主窗口菜单不重复放
        pass

    def hideEvent(self, event):
        self._preview_timer.stop()
        self.controller.cancel_preview()
        self.overlay.close_overlay()
        super().hideEvent(event)

    def closeEvent(self, event):
        # 显式退出时不能再拦截关闭，否则 QApplication.quit() 会被取消。
        if getattr(self.controller, "_quitting", False) is True:
            event.accept()
            return
        if self.controller.settings.minimize_to_tray and getattr(self.controller, "tray_available", False):
            self.hide()
            event.ignore()
            # 规范 §七.5：不用托盘气泡（会响铃）。窗口已经藏了，
            # 提示条自动退到屏幕右下角那一种落点（见 toast.py）。
            self.controller.notify("", "已最小化到托盘，双击托盘图标可重新打开", force=True)
            return
        # 有后台任务时保留窗口，显示等待状态；任务结束后再真正退出。
        if self.controller.pool._live:
            event.ignore()
        else:
            event.accept()
        self.controller.quit()
