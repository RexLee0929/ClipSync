"""配色：唯一品牌色来源是程序图标（规范 §三）。

把 resources/clipsync.ico 渲染成 64×64，剔掉半透明 / 近白近黑 / 灰阶像素，
按 H/10°、S/0.1、L/0.1 三维分桶取众数，再把相邻桶按**桶内真实 H/S 求和**加权平均，
得到 (H, S)；亮度 L 由用途固定，绝不从图标取（否则换图标界面会变形）。

派生结果（三个用途色）：
    强调色   HSL(H, min(S·1.05,.95), .245)   —— 主按钮底、勾选、链接、选中态
    强调暗   HSL(H, min(S·1.10,.95), .175)   —— 按下态
    浅底     HSL(H, .32, .93)                —— 选中胶囊、轻提示

取不出主色（纯黑白线稿、彩色渐变）时回落种子 #1B8F72，且与正常路径共用同一套派生函数。
"""

from __future__ import annotations

import os
from typing import Tuple

from PyQt6.QtCore import QPointF, QSize, Qt
from PyQt6.QtGui import QColor, QIcon, QImage, QPainter, QPen, QPixmap

FALLBACK_SEED = (0x1B, 0x8F, 0x72)   # 只在图标取不出主色时用

# 中性色（不参与派生，保证任何图标下都可读）。
# 与 ComicConverter / OAIRouter / txtFormat 同一套灰阶：三个程序的卡片边、
# 悬停底、状态栏都是这几个值，四个程序摆在一起才像一家人。
INK = "#1B1B1B"          # 标题文字
BODY = "#5C5C5C"         # 正文 / 次要文字
MUTED = "#8A8A8A"        # 更弱的说明文字（也是菜单快捷键列的颜色，规范 §五.1）
LINE = "#E1E1E1"         # 分隔线、卡片边框
SURFACE = "#FFFFFF"      # 卡片底
WINDOW_BG = "#F3F3F3"    # 窗口 / 菜单栏 / 标题栏底色
CARD_IDLE = "#FAFAFA"    # 卡片未选中底 / 表头底
CARD_BORDER = "#D6D6D6"  # 输入框 / 次按钮的边（比 LINE 深一档）
HOVER = "#F5F5F5"        # 悬停底（菜单项、按钮、列表行）
PRESSED = "#EBEBEB"      # 按下底
HOVER_LINE = "#E8E8E8"   # 菜单栏一级项悬停
DISABLED = "#B5B5B5"     # 禁用文字
TRACK = "#ECECEC"        # 自绘进度条轨道
STATUS_BG = "#EEEEEE"    # 状态栏比窗口底深一档（规范 §六）
STATUS_LINE = "#E0E0E0"
#: 警示色（降级 / 需要用户注意但不阻断）。规范 §七.2：语义色「一处定义、全程复用」，
#: 取 Windows 语义色系的警告色，`dialog.py` 直接引用这里，不再自己写一份。
WARN = "#9D5D00"
# 语义色（规范 §七.2：唯一允许写死、不参与派生的两个值）
ERROR = "#C42B1C"
ERROR_DARK = "#A02016"

#: 界面字体（与另外三个程序一致）
FONT_FAMILY = "Microsoft YaHei UI"
FONT_PX = 12             # 正文基准字号


# --------------------------------------------------------------------------- HSL
def _rgb_to_hsl(r: int, g: int, b: int) -> Tuple[float, float, float]:
    r_, g_, b_ = r / 255.0, g / 255.0, b / 255.0
    mx, mn = max(r_, g_, b_), min(r_, g_, b_)
    l = (mx + mn) / 2
    if mx == mn:
        return 0.0, 0.0, l
    d = mx - mn
    s = d / (2 - mx - mn) if l > 0.5 else d / (mx + mn)
    if mx == r_:
        h = ((g_ - b_) / d + (6 if g_ < b_ else 0)) / 6
    elif mx == g_:
        h = ((b_ - r_) / d + 2) / 6
    else:
        h = ((r_ - g_) / d + 4) / 6
    return h, s, l


def _hsl_to_rgb(h: float, s: float, l: float) -> Tuple[int, int, int]:
    c = (1 - abs(2 * l - 1)) * s
    x = c * (1 - abs(h * 6 % 2 - 1))
    m = l - c / 2
    i = int(h * 6) % 6
    r, g, b = [(c, x, 0), (x, c, 0), (0, c, x), (0, x, c), (x, 0, c), (c, 0, x)][i]
    return (round((r + m) * 255), round((g + m) * 255), round((b + m) * 255))


def _hex(rgb: Tuple[int, int, int]) -> str:
    return "#%02X%02X%02X" % rgb


# --------------------------------------------------------------------------- 取主色
def seed_from_icon(icon: QIcon) -> Tuple[float, float]:
    """返回 (h, s)，h/s 都是 0..1。取不出主色时返回兜底种子的 H/S。"""
    try:
        pm = icon.pixmap(QSize(64, 64))
        if pm.isNull():
            raise ValueError("icon is null")
        img = pm.toImage().convertToFormat(QImage.Format.Format_ARGB32)
    except Exception:
        h, s, _ = _rgb_to_hsl(*FALLBACK_SEED)
        return h, s

    # 分桶：h 分 36 档（10°），s/l 各 10 档
    hist = {}
    valid = 0
    for y in range(img.height()):
        for x in range(img.width()):
            px = img.pixelColor(x, y)
            if px.alpha() < 200:
                continue
            h, s, l = _rgb_to_hsl(px.red(), px.green(), px.blue())
            if l > 0.92 or l < 0.12 or s < 0.18:
                continue
            key = (int(h * 36) << 16) | (int(s * 10) << 8) | int(l * 10)
            slot = hist.setdefault(key, [0, 0.0, 0.0])
            slot[0] += 1
            slot[1] += h
            slot[2] += s
            valid += 1

    if not hist:
        h, s, _ = _rgb_to_hsl(*FALLBACK_SEED)
        return h, s

    best_key, best_n = max(hist.items(), key=lambda kv: kv[1][0])[0], max(v[0] for v in hist.values())
    if valid == 0 or best_n / valid < 0.08:      # 颜色太分散，当作没有主色
        h, s, _ = _rgb_to_hsl(*FALLBACK_SEED)
        return h, s

    bh, bs = best_key >> 16, (best_key >> 8) & 0xFF
    wsum = hsum = ssum = 0.0
    for key, (n, sh, ss) in hist.items():
        hh, ss_b = key >> 16, (key >> 8) & 0xFF
        hue_distance = abs(hh - bh)
        if min(hue_distance, 36 - hue_distance) > 1 or abs(ss_b - bs) > 1:
            continue
        wsum += n
        # 跨越红色边界时先展开色相，避免 359° 与 1° 平均到青色。
        if bh == 0 and hh == 35:
            sh -= n
        elif bh == 35 and hh == 0:
            sh += n
        hsum += sh          # 用桶内真实 H/S 求和，不用桶中心（否则 S 会偏 ±0.05）
        ssum += ss
    if wsum <= 0:
        h, s, _ = _rgb_to_hsl(*FALLBACK_SEED)
        return h, s
    return (hsum / wsum) % 1.0, ssum / wsum


# --------------------------------------------------------------------------- 主题
class Theme:
    """全局配色。启动时 Build(icon) 一次，页面只引用属性名，不出现品牌色字面值。"""

    accent = "#126B55"
    accent_dark = "#0B4A3B"
    accent_soft = "#E7F3F0"
    seed_h = 0.0
    seed_s = 0.0
    check_icon = ""          # 勾号 PNG 的绝对路径（build 时生成）
    _built = False

    @classmethod
    def build(cls, icon: QIcon):
        if cls._built:
            return cls
        h, s = seed_from_icon(icon)
        cls.apply(h, s)
        cls._make_check_icon()
        cls._built = True
        return cls

    @classmethod
    def apply(cls, h: float, s: float):
        """正常路径与兜底路径共用（规范 §二.5 的反面清单：不许写两套派生）。"""
        s = max(s, 0.35)
        cls.seed_h, cls.seed_s = h, s
        cls.accent = _hex(_hsl_to_rgb(h, min(s * 1.05, 0.95), 0.245))
        cls.accent_dark = _hex(_hsl_to_rgb(h, min(s * 1.10, 0.95), 0.175))
        cls.accent_soft = _hex(_hsl_to_rgb(h, 0.32, 0.93))

    @classmethod
    def hue_offset(cls, frac: float, sat: float = 0.55, light: float = 0.42) -> str:
        """类型标记色：种子色相偏移 frac（规范 §三：色源只有图标派生，不写死字面值）。

        用于列表里「文本 / 图片 / 文件」的类型块 —— 要求彼此可区分，
        又必须随程序图标换色而联动，所以从种子色相 ±1/3 圆周取色。
        """
        return _hex(_hsl_to_rgb((cls.seed_h + frac) % 1.0, sat, light))

    @classmethod
    def _make_check_icon(cls):
        """生成**白色**勾号 PNG，供 QSS 的复选框引用。

        QSS 画不出勾号（indicator:checked 只能填成实心方块），所以画一张 16×16 的
        PNG 写进缓存目录、样式表用绝对路径引用。勾是白的：勾选框选中时整个方块填
        强调色（与 txtFormat / OAIRouter 的复选框一致），白勾压在实心底上。
        """
        try:
            from clipsync_win import paths

            path = os.path.join(paths.cache_dir(), "theme-check.png")
            from clipsync_win import icons

            pm = icons.pixmap("check", "#FFFFFF", 16)
            pm.save(path, "PNG")
            cls.check_icon = path.replace("\\", "/")
        except Exception:
            cls.check_icon = ""

    # ------------------------------------------------------------------ QSS
    @classmethod
    def stylesheet(cls) -> str:
        """全局样式表：与 ComicConverter / OAIRouter / txtFormat 同一套设计令牌。

        共用的一套数（四个程序摆一起才像一家人）：
          字体 Microsoft YaHei UI 12px；按钮/输入框圆角 **4**、卡片 8、表格 6；
          次按钮白底 + 1px `#D6D6D6` 边、悬停 `#F5F5F5`、按下 `#EBEBEB`；
          主按钮实心强调色**无边框**、悬停不变色、按下加深；
          复选框选中 = **实心强调色 + 白勾**（不是白底描边）；
          表头 `#FAFAFA` 11px、状态栏 `#EEEEEE` + 上边线。

        注意 QSS 里的 font-size 会压过 setFont，需要改字号时整表重设。
        """
        check_img = f' image: url("{cls.check_icon}");' if cls.check_icon else ""
        return f"""
        * {{
            font-family: "{FONT_FAMILY}";
            font-size: {FONT_PX}px;
        }}
        /* 窗口底色必须写在 QWidget 之前、且**不要**给 QWidget 设 background：
           QSS 里同权重（都是类型选择器）按「后写的赢」，给 QWidget 加
           background: transparent 会盖掉 QDialog 的底色 —— 对话框客户区不再绘制，
           Windows 露出未初始化的窗口表面，整窗就是黑的（设置 / 登录框实测全黑）。 */
        QMainWindow, QDialog {{ background: {WINDOW_BG}; }}
        QWidget {{ color: {INK}; }}
        QLabel {{ color: {BODY}; background: transparent; }}
        QLabel[role="title"] {{ color: {INK}; font-size: 14px; font-weight: 600; }}
        QLabel[role="strong"] {{ color: {INK}; font-weight: 600; }}
        QLabel[role="muted"] {{ color: {MUTED}; }}
        QLabel[role="hint"] {{ color: {MUTED}; font-size: 11px; }}
        QLabel[role="warn"] {{ color: {WARN}; }}
        QStatusBar QLabel[role="error"] {{ color: {ERROR}; }}

        /* 菜单栏：与内容区同底色，无下边框（§五.1：一级项内边距 11,5、悬停圆角 4） */
        QMenuBar {{ background: {WINDOW_BG}; border: none; padding: 2px 6px; }}
        QMenuBar::item {{ padding: 5px 11px; background: transparent; border-radius: 4px; }}
        QMenuBar::item:selected {{ background: {HOVER_LINE}; }}
        /* 弹层：白色圆角卡片 + 1px 边框（条目自绘，这里只管尺寸） */
        QMenu {{ background: {SURFACE}; border: 1px solid {LINE}; border-radius: 8px; padding: 5px; }}
        /* 图标列：Qt 自动在 item 左侧留出图标宽度（16px）+ 间距，文字紧随图标。
           padding-left 取 6px —— 实测「图标墨迹 → 文字」间距正好 12px（规范 §五.1）。
           千万别再叠一个 22px：那是图标列本身，会把文字推得离图标很远。 */
        QMenu::item {{ padding: 7px 22px 7px 6px; border-radius: 4px; color: {INK}; }}
        QMenu::item:selected {{ background: {HOVER}; }}
        QMenu::item:disabled {{ color: {MUTED}; }}
        /* 勾选由图标列画强调色勾（MenuBuilder 处理），系统 indicator 不参与 */
        QMenu::indicator {{ width: 0; height: 0; }}
        QMenu::separator {{ height: 1px; background: {LINE}; margin: 5px 10px; }}

        /* 内容区卡片 */
        QFrame[role="card"] {{ background: {SURFACE}; border: 1px solid {LINE}; border-radius: 8px; }}
        QFrame[role="panel"] {{ background: {WINDOW_BG}; border: none; }}

        /* 按钮：圆角 4、白底细边、悬停浅灰（与 txtFormat 的次按钮同款） */
        QPushButton {{
            background: {SURFACE}; border: 1px solid {CARD_BORDER}; border-radius: 4px;
            padding: 5px 14px; min-height: 22px; color: {INK};
        }}
        QPushButton:hover {{ background: {HOVER}; border-color: {CARD_BORDER}; }}
        QPushButton:pressed {{ background: {PRESSED}; color: {BODY}; }}
        QPushButton:disabled {{ color: {DISABLED}; border-color: {LINE}; background: {CARD_IDLE}; }}
        /* 主按钮：实心强调色、**无边框**（有边框会和实心块叠出深色描边） */
        QPushButton[role="primary"] {{
            background: {cls.accent}; border: none; color: #FFFFFF; font-weight: 600;
        }}
        /* 悬停不变色（实心色块一变色就像状态翻转），只有按下加深 */
        QPushButton[role="primary"]:hover {{ background: {cls.accent}; }}
        QPushButton[role="primary"]:pressed {{ background: {cls.accent_dark}; }}
        QPushButton[role="primary"]:disabled {{ background: {CARD_BORDER}; color: #FFFFFF; }}
        /* 危险操作：语义色红（规范 §七.3），不参与派生 */
        QPushButton[role="danger"] {{
            background: {ERROR}; border: none; color: #FFFFFF; font-weight: 600;
        }}
        QPushButton[role="danger"]:hover {{ background: {ERROR}; }}
        QPushButton[role="danger"]:pressed {{ background: {ERROR_DARK}; }}
        QPushButton[role="link"] {{
            background: transparent; border: none; color: {cls.accent}; padding: 2px 4px; text-align: left;
        }}
        QPushButton[role="link"]:hover {{ color: {cls.accent_dark}; text-decoration: underline; }}
        /* 纯图标按钮（连接卡片上的「刷新延迟」）：无底无边、方方正正，悬停才出浅灰底 */
        QPushButton[role="icon"] {{
            background: transparent; border: none; padding: 0; min-height: 0; border-radius: 4px;
        }}
        QPushButton[role="icon"]:hover {{ background: {HOVER}; }}
        QPushButton[role="icon"]:pressed {{ background: {PRESSED}; }}
        QPushButton[role="icon"]:disabled {{ background: transparent; }}
        /* 窄容器里的并排按钮（连接卡片底部三个）：只收左右内边距，高度与次按钮一致 */
        QPushButton[role="compact"] {{ padding: 5px 10px; }}
        /* 列表对齐切换（左 / 中 / 右）：三个小图标按钮，选中项浅蓝底 + 描边 */
        QPushButton[role="segment"] {{
            background: transparent; border: 1px solid transparent;
            padding: 0; min-height: 0; border-radius: 4px;
        }}
        QPushButton[role="segment"]:hover {{ background: {HOVER}; }}
        QPushButton[role="segment"]:checked {{
            background: {cls.accent_soft}; border-color: {cls.accent};
        }}

        /* 列表 / 表格：圆角 6、表头浅灰卡底 11px（txtFormat 同款） */
        QTableView {{
            background: {SURFACE}; border: 1px solid {LINE}; border-radius: 6px;
            gridline-color: transparent; selection-background-color: {cls.accent_soft};
            selection-color: {INK}; alternate-background-color: {SURFACE};
            outline: none;   /* 选中行的焦点虚线框会盖在缩略图上，去掉 */
        }}
        QTableView::item {{ padding: 6px 4px; border-bottom: 1px solid #F2F2F2; }}
        QTableView::item:hover {{ background: {HOVER}; }}
        QTableView::item:selected {{ background: {cls.accent_soft}; color: {INK}; }}
        QHeaderView::section {{
            background: {CARD_IDLE}; color: {BODY}; border: none;
            border-bottom: 1px solid {LINE}; padding: 5px 6px;
            font-size: 11px; font-weight: 600;
        }}
        QTableCornerButton::section {{ background: {CARD_IDLE}; border: none; }}

        /* 输入：圆角 4，聚焦时强调色边 + 2px 底边（txtFormat 同款） */
        QLineEdit, QSpinBox, QComboBox {{
            background: {SURFACE}; border: 1px solid {CARD_BORDER}; border-radius: 4px;
            padding: 5px 9px; min-height: 22px; color: {INK};
        }}
        QLineEdit:hover, QSpinBox:hover, QComboBox:hover {{ border-color: {CARD_BORDER}; }}
        QLineEdit:focus, QSpinBox:focus, QComboBox:focus {{
            border: 1px solid {cls.accent}; border-bottom: 2px solid {cls.accent};
        }}
        QLineEdit:disabled, QComboBox:disabled {{ color: {DISABLED}; background: {CARD_IDLE}; }}
        QComboBox::drop-down {{ border: none; width: 26px; }}
        /* 数字框不要上下箭头：滚轮和直接输入就够，箭头还占宽度。
           注意只能用 QSS 收成 0 宽 —— setButtonSymbols(NoButtons) 配合 QSS 时
           会把编辑区算成 0 宽，数字整个不显示。 */
        QSpinBox::up-button, QSpinBox::down-button {{
            width: 0; height: 0; border: none; background: transparent;
        }}
        QSpinBox {{ padding-right: 9px; }}

        /* 勾选：选中 = 实心强调色 + 白勾（QSS 画不出勾，主题生成 PNG 后用 image 引用） */
        QCheckBox {{ color: {INK}; spacing: 8px; padding: 2px 0; background: transparent; }}
        QCheckBox::indicator {{ width: 16px; height: 16px; border: 1px solid {CARD_BORDER};
                               border-radius: 4px; background: {SURFACE}; }}
        QCheckBox::indicator:hover {{ border-color: {cls.accent}; }}
        QCheckBox::indicator:checked {{ background: {cls.accent}; border-color: {cls.accent};{check_img} }}

        /* 分区：小标题 + 内容（不用 QGroupBox 的边框标题，标题位置才稳） */
        QGroupBox {{ border: 1px solid {LINE}; border-radius: 8px; margin-top: 14px;
                     background: {SURFACE}; padding: 12px 10px 8px 10px; font-weight: 600; }}
        QGroupBox::title {{ subcontrol-origin: margin; left: 10px; padding: 0 5px;
                            color: {BODY}; font-weight: 600; }}

        /* 标签页：与 txtFormat 同款（无边框、选中项白底 + 2px 强调色下边线） */
        QTabWidget::pane {{ border: none; background: transparent; }}
        QTabBar::tab {{
            background: transparent; padding: 6px 14px; margin-right: 4px;
            border-radius: 4px; color: {BODY};
        }}
        QTabBar::tab:hover {{ background: {HOVER}; }}
        QTabBar::tab:selected {{
            color: {INK}; background: {SURFACE};
            border-bottom: 2px solid {cls.accent}; font-weight: 600;
        }}

        /* 进度条：自绘轨道，填充走派生色 */
        QProgressBar {{
            background: {HOVER}; border: none; border-radius: 3px; height: 4px; text-align: center;
        }}
        QProgressBar::chunk {{ background: {cls.accent}; border-radius: 3px; }}

        /* 状态栏 26px：只放运行时状态（比窗口底深一档，规范 §六） */
        QStatusBar {{ background: {STATUS_BG}; border-top: 1px solid {STATUS_LINE};
                      color: {BODY}; min-height: 26px; max-height: 26px; font-size: 11.5px; }}
        QStatusBar::item {{ border: none; }}
        QStatusBar QLabel {{ color: {BODY}; padding: 0 12px; background: transparent;
                             font-size: 11.5px; }}

        QScrollArea {{ background: transparent; border: none; }}
        QScrollBar:vertical {{ background: transparent; width: 12px; margin: 2px; }}
        QScrollBar::handle:vertical {{ background: #C9C9C9; border-radius: 3px; min-height: 28px; }}
        QScrollBar::handle:vertical:hover {{ background: #A8A8A8; }}
        QScrollBar:horizontal {{ background: transparent; height: 12px; margin: 2px; }}
        QScrollBar::handle:horizontal {{ background: #C9C9C9; border-radius: 3px; min-width: 28px; }}
        QScrollBar::handle:horizontal:hover {{ background: #A8A8A8; }}
        QScrollBar::add-line, QScrollBar::sub-line {{ height: 0; width: 0; }}
        QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}
        /* 提示气泡：白底深字 + 细边（与另外三个程序一致，不用系统黑底） */
        QToolTip {{ background: {SURFACE}; color: {INK}; border: 1px solid {LINE};
                    border-radius: 6px; padding: 6px 9px; }}
        """

