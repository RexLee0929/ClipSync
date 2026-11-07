"""把菜单数据表建成的 QMenuBar / 托盘弹出菜单（规范 §五.2：建树逻辑独立）。

只做「数据 → 控件」的翻译，不含任何业务判断；点击一律交给同一个分发器。
可勾选项按规范在**图标列**画强调色勾（2.2 描边），不画系统方块。

主窗口菜单栏（build / QMenuBar）和托盘菜单（build_popup / QMenu）
吃的是**同一份 menu.build() 数据、同一个类实例的一套 action 状态**——
托盘只挑常用几项（menu.tray()），不另写文案，避免两边漂移。
"""

from __future__ import annotations

import sys
from typing import Callable, Dict, List, Tuple

from PyQt6.QtCore import QPoint, QRectF, QSize, Qt
from PyQt6.QtGui import QAction, QColor, QFont, QKeySequence, QPainter, QPen
from PyQt6.QtWidgets import QMenuBar, QMenu, QWidget

from clipsync_win import icons
from clipsync_win.menu import Item, UPLOAD_CLIP, build, tray
from clipsync_win.theme import INK, LINE, MUTED, SURFACE, Theme
from clipsync_win.version import EMAIL


def _plain(text: str) -> str:
    """剥掉助记符：自绘时 Qt 不会替我们去掉 `&`，直接画会显示成「同步(&S)」。"""
    return text.replace("&", "")


def _split(text: str) -> Tuple[str, str]:
    """把「正文\\t快捷键」拆成两段（正文已剥助记符）。"""
    name, _, gesture = _plain(text).partition("\t")
    return name, gesture


class Menu(QMenu):
    """自绘弹层菜单（规范 §五.1，几何与配色对齐 txtFormat 的同名实现）。

    Qt 的 QMenu 有两个 QSS 够不着的死角，条目只能全部自己画：
      * 快捷键没有独立样式入口 —— Fusion 把快捷键和正文画成同一个墨色
        （调色板试过无效，实测仍是 #1B1B1B）；
      * QMenu::separator 的 margin 不生效 —— 分隔线横穿整个弹层。

    几何：弹层白底 1px 边框圆角 8、内容内边距 5；图标列 22 宽（墨迹 x≈17..33），
    文本左缘 = 弹层左缘 + 48（§五.1）；可勾选项勾上时图标列画强调色勾、
    未勾时留空（列宽不塌）；快捷键右对齐灰字；分隔线左右各留 10。

    **圆角走逐像素 alpha，不用 setMask**：mask 的区域只有整数逻辑像素分辨率，
    150% 屏上 8px 圆角会被切成 4~5 物理像素一级的台阶（放大看像斜切一刀）。
    配套三件事，缺一个就出毛病（规范 §十三.6 的三个坑）：
    `NoDropShadowWindowHint`（否则透明 + 系统投影 = 黑角）、
    `WA_TranslucentBackground`（否则卡片外是窗口底色）、
    DWM 关掉 Win11 的二次圆角。
    """

    _PAD = 5          # 弹层内容内边距
    _ICON_X = 11      # 条目内图标列起点（弹层坐标 = 1 边框 + 5 内边距 + 11 = 17）
    _ICON_COL = 22    # 图标列宽
    _TEXT_X = 42      # 条目内文本起点（弹层坐标 = 1 + 5 + 42 = 48）
    _RADIUS = 8

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # 圆角靠逐像素 alpha：setMask 的区域只有整数逻辑像素分辨率，
        # 150% 屏上 8px 圆角会被切成 4~5 物理像素一级的台阶（实机放大看是斜切）。
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setWindowFlags(self.windowFlags()
                            | Qt.WindowType.NoDropShadowWindowHint
                            | Qt.WindowType.FramelessWindowHint)
        # 弹出布局前设置最小宽度；Python 的 sizeHint 覆盖不会被 Qt 内部布局采用。
        self.aboutToShow.connect(lambda: self.setMinimumWidth(self._needed_width()))

    # ------------------------------------------------------------------ 外观
    def _no_round_corners(self):
        """Win11 会给弹出窗再套一层系统圆角，和自绘的 8px 叠加把角切黑。"""
        if not sys.platform.startswith("win"):
            return
        try:
            import ctypes
            from ctypes import byref, c_int

            DWMWA_WINDOW_CORNER_PREFERENCE = 33
            DWMWCP_DONOTROUND = 1
            ctypes.windll.dwmapi.DwmSetWindowAttribute(
                int(self.winId()), DWMWA_WINDOW_CORNER_PREFERENCE,
                byref(c_int(DWMWCP_DONOTROUND)), ctypes.sizeof(c_int))
        except Exception:
            pass

    def resizeEvent(self, event):                    # noqa: N802 - Qt 命名
        super().resizeEvent(event)
        self._no_round_corners()

    def showEvent(self, event):                      # noqa: N802 - Qt 命名
        super().showEvent(event)
        self._no_round_corners()

    # ------------------------------------------------------------------ 尺寸
    def _needed_width(self) -> int:
        """按自绘几何算「装得下」的最小宽度。

        Qt 自己算的宽度是按 QSS 的 item padding 来的，和这里的固定 48 文本左缘
        不是一套数；不兜一下，助记符或长快捷键会把文字顶出弹层右缘被裁掉。
        """
        fm = self.fontMetrics()
        best = 0
        for action in self.actions():
            if action.isSeparator() or not action.isVisible():
                continue
            name, gesture = _split(action.text())
            reserved = (24 if action.menu() is not None else
                        22 + fm.horizontalAdvance(gesture) if gesture else 10)
            w = self._TEXT_X + fm.horizontalAdvance(name) + reserved
            best = max(best, w)
        return best + 2 * (self._PAD + 1) + 2

    def sizeHint(self) -> QSize:                     # noqa: N802 - Qt 命名
        base = super().sizeHint()
        return QSize(max(base.width(), self._needed_width()), base.height())

    # ------------------------------------------------------------------ 绘制
    def paintEvent(self, event):                     # noqa: N802 - Qt 命名
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)

        # ---- 白色圆角卡片：底 + 1px 边框（卡片之外保持透明，窗口是逐像素 alpha 的）
        card = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        p.setPen(QPen(QColor(LINE), 1))
        p.setBrush(QColor(SURFACE))
        p.drawRoundedRect(card, self._RADIUS, self._RADIUS)

        for action in self.actions():
            if not action.isVisible():
                continue
            rect = self.actionGeometry(action).intersected(self.rect().adjusted(self._PAD, 0, -self._PAD, 0))
            # QMenu 缓存的条目宽度可能小于弹层最小宽度；横向绘制使用卡片的内容区。
            rect.setRight(self.width() - self._PAD - 1)
            if action.isSeparator():
                # 分隔线：1px，左右各留 10（QSS 的 margin 对它无效）
                y = rect.center().y()
                p.setPen(QPen(QColor(LINE), 1))
                p.drawLine(QPoint(self._PAD + 5, y), QPoint(self.width() - self._PAD - 5, y))
                continue
            self._draw_item(p, action, rect)
        p.end()

    def _draw_item(self, p: QPainter, action, rect) -> None:
        hovered = action is self.activeAction() and action.isEnabled()
        if hovered:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor("#F5F5F5"))
            p.drawRoundedRect(QRectF(rect).adjusted(1.0, 0.5, -1.0, -0.5), 4, 4)

        icon_x = rect.x() + self._ICON_X
        text_x = rect.x() + self._TEXT_X

        # ---- 图标列：可勾选项画强调色勾（与图标互斥）；普通项显示 16×16 图标
        if action.isCheckable() and action.isChecked():
            pm = icons.pixmap("check", Theme.accent, 14)
            p.drawPixmap(icon_x + (self._ICON_COL - 14) // 2,
                         rect.y() + (rect.height() - 14) // 2, pm)
        elif not action.icon().isNull():
            pm = action.icon().pixmap(16, 16)
            p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            p.drawPixmap(QRectF(icon_x + max(0, (self._ICON_COL - 16) // 2),
                                rect.y() + (rect.height() - 16) // 2, 16, 16).toRect(), pm)
            p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, False)

        # ---- 正文（快捷键段以 \t 跟在文字后，这里拆开分别画：正文墨色、快捷键灰）
        p.save()
        p.setFont(self.font())
        if not action.isEnabled():
            p.setOpacity(0.45)
        fm = p.fontMetrics()
        baseline = rect.y() + (rect.height() - fm.height()) // 2 + fm.ascent()
        name, gesture = _split(action.text())
        p.setPen(QColor(INK))
        reserved = 24 if action.menu() is not None else (22 + fm.horizontalAdvance(gesture) if gesture else 10)
        name = fm.elidedText(name, Qt.TextElideMode.ElideRight,
                             max(0, rect.right() - text_x - reserved))
        p.drawText(QPoint(text_x, baseline), name)
        p.restore()

        # ---- 右侧：快捷键（灰）或子菜单箭头
        if action.menu() is not None:
            pm = icons.pixmap("chevron-right", MUTED, 16)
            p.drawPixmap(rect.right() - 20, rect.center().y() - 8, pm)
        elif gesture:
            font = QFont(self.font())
            font.setPixelSize(max(10, fm.height() - 5))
            p.save()
            p.setFont(font)
            sfm = p.fontMetrics()
            baseline = rect.y() + (rect.height() - sfm.height()) // 2 + sfm.ascent()
            p.setPen(QColor(MUTED))
            p.drawText(QPoint(rect.right() - 10 - sfm.horizontalAdvance(gesture), baseline),
                       gesture)
            p.restore()


class MenuBuilder:
    """构建菜单并保留 action 索引（可勾选项要回填勾号）。"""

    def __init__(self, parent: QWidget, handler: Callable[[Item], None], icon_color: str = INK):
        self.parent = parent
        self.handler = handler
        self.icon_color = icon_color
        self.actions: Dict[str, QAction] = {}      # command → action
        self.groups: Dict[str, List[QAction]] = {}  # group → actions
        self._value_of: Dict[int, str] = {}         # id(action) → 组内取值
        self._command_of: Dict[int, str] = {}       # id(action) → command
        self._upload_actions = []
        self.menu = None                            # build() 产出的 QMenuBar

    # ------------------------------------------------------------------ 组装
    def build(self) -> QMenuBar:
        """主窗口菜单栏：五个一级菜单（弹层用自绘 Menu）。"""
        bar = self.menu = QMenuBar(self.parent)
        for title, items in build(EMAIL):
            m = Menu(bar)
            m.setTitle(title)
            self._fill(m, items, register_shortcuts=True)
            bar.addMenu(m)
        settings = getattr(getattr(self.parent, 'controller', None), 'settings', None)
        self.set_upload_hotkey(getattr(settings, 'hotkey', 'Ctrl+Alt+V'))
        return bar

    def build_popup(self) -> QMenu:
        """托盘菜单：同一张数据表里挑常用几项，平铺成一张卡片（规范 §五.6）。"""
        root = Menu(self.parent)
        self._fill(root, tray(EMAIL))
        settings = getattr(getattr(self.parent, 'controller', None), 'settings', None)
        self.set_upload_hotkey(getattr(settings, 'hotkey', 'Ctrl+Alt+V'))
        return root

    def _fill(self, menu: QMenu, items: List[Item], register_shortcuts=False):
        for it in items:
            if it.is_sep:
                menu.addSeparator()
                continue
            # 上传由系统全局热键负责；其余快捷键只在主窗口注册一次。
            label = f"{it.text}\t{it.gesture}" if it.gesture else it.text
            act = QAction(label, menu)
            if it.command == UPLOAD_CLIP:
                self._upload_actions.append((act, it.text))
            elif register_shortcuts and it.gesture:
                act.setShortcut(QKeySequence(it.gesture))
                act.setShortcutContext(Qt.ShortcutContext.WindowShortcut)
            if it.icon:
                act.setIcon(icons.icon(it.icon, self.icon_color, 16))
            if it.gesture:
                act.setToolTip(f"{it.text}（{it.gesture}）")
            if it.group:
                act.setCheckable(True)
                # 透明占位图占住图标位：勾号由 paintEvent 画，列宽不塌（规范 §五.1）
                act.setIcon(icons.blank(16))
                self.groups.setdefault(it.group, []).append(act)
                self._value_of[id(act)] = it.value
            act.triggered.connect(lambda _checked=False, item=it: self.handler(item))
            menu.addAction(act)
            if it.command:
                self.actions[it.command] = act
                self._command_of[id(act)] = it.command

    def set_upload_hotkey(self, gesture: str):
        for act, text in self._upload_actions:
            act.setText(f"{text}\t{gesture}" if gesture else text)
            act.setToolTip(f"{text}（{gesture}）" if gesture else text)

    # ------------------------------------------------------------------ 勾选同步
    def set_check(self, group: str, value: str, on: bool):
        """把某组的勾号刷成「value 这一项 = on」，其余项取消。

        勾的**画法**归 paintEvent（勾与图标互斥），这里只管状态 ——
        之前这里既 setIcon 勾号、paintEvent 又画一遍，两处各说一套。
        """
        for act in self.groups.get(group, []):
            if self._value_of.get(id(act)) != value:
                continue
            act.setChecked(bool(on))

    def is_checked(self, command: str) -> bool:
        act = self.actions.get(command)
        return bool(act and act.isChecked())
