"""帮助 → 关于（规范 §七）：宽高按内容自动拟合，三段式竖排。

① 白色圆角卡片：程序名 +（版本号紧跟其后，同字号、强调色）+ 副标题 + 简介 +
   「主要功能」+「快捷键」+ 页脚小字，可选中的富文本（QTextBrowser）。
② 联系条：作者 + 邮箱胶囊，点了复制到剪贴板，1.6 秒后提示消失。
③ 按钮栏：只有一个「关闭」。

文案在 resources/ABOUT.md（占位符替换），不写进代码；改一句话不用改这里。
"""

from __future__ import annotations

import html
import os
import re
from typing import List

from PyQt6.QtCore import Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QGuiApplication
from PyQt6.QtWidgets import (
    QDialog, QFrame, QHBoxLayout, QLabel, QPushButton, QTextBrowser, QVBoxLayout, QWidget,
)

from clipsync_win import icons, paths
from clipsync_win.dialog import content_width
from clipsync_win.theme import BODY, INK, LINE, MUTED, SURFACE, Theme, WINDOW_BG
from clipsync_win.version import APP_NAME, AUTHOR, EMAIL, TAGLINE, version_string

# --------------------------------------------------------------------------- 文案
def _about_markdown() -> str:
    path = paths.resource_path("resources", "ABOUT.md")
    try:
        with open(path, "r", encoding="utf-8") as f:
            return f.read()
    except Exception:
        return f"## **{{NAME}}** **{{VERSION}}**\n{{TAGLINE}}\n"


def _substitute(text: str) -> str:
    return (text.replace("{NAME}", APP_NAME)
                .replace("{VERSION}", version_string())
                .replace("{AUTHOR}", AUTHOR)
                .replace("{TAGLINE}", TAGLINE)
                .replace("{EMAIL}", EMAIL))


def render_html(markdown: str) -> str:
    """轻量 Markdown → 富文本。

    规则逐条对齐 ComicConverter 的 AboutDoc.cs（实测像素换算成 DIP）：
      * `## **名字** **版本**` 标题段：19px 半粗，程序名正文色、版本号强调色
      * 标题后的第一个段落 = 副标题：12px 灰字，**紧贴标题**（上边距 0）
      * `**小节**`：12px 半粗；后面若跟着普通行（中间可隔一个空行）→ 合并同段
      * `- 条目`：圆点用强调色，悬挂缩进（文字左边界 40.5，圆点起点 31.3）
      * 普通行：同一空行块内相邻行合并成一段（硬换行）
      * `© ` 开头的行：所在段落降为 11px 灰字页脚
      * 块间距一律只给上边距 12；列表项之间 0，列表首项带 12
    """
    lines = _substitute(markdown).replace("\r\n", "\n").split("\n")
    acc, ink, muted, dim = Theme.accent, INK, BODY, MUTED

    out: List[str] = []
    pending: List[str] = []      # 当前空行块里攒的普通行
    footer_block = False         # 当前块里出现过 © 行 → 页脚样式
    subtitle_done = False        # 标题后的第一个段落已经处理过
    list_started = False         # 上一段是列表项

    def flush():
        nonlocal pending, footer_block, subtitle_done, list_started
        if not pending:
            return
        text = "<br>".join(esc(x) for x in pending)
        if footer_block:
            out.append(f'<p style="margin:12px 0 0 0;font-size:11px;color:{dim}">{text}</p>')
        elif not subtitle_done and out:
            # 标题后的第一个段落固定当副标题：灰字、紧贴标题
            out.append(f'<p style="margin:0;font-size:12px;color:{muted}">{text}</p>')
            subtitle_done = True
        else:
            out.append(f'<p style="margin:12px 0 0 0;font-size:12px;color:{ink}">{text}</p>')
        pending = []
        footer_block = False
        list_started = False

    def esc(s: str) -> str:
        """转义 + 行内 **加粗**。"""
        parts = html.escape(s).split("**")
        return "".join(
            ("<b>" + p + "</b>") if (i % 2 == 1) else p for i, p in enumerate(parts))

    i, n = 0, len(lines)
    while i < n:
        raw = lines[i].rstrip()
        stripped = raw.strip()

        if not stripped:
            flush()
            i += 1
            continue

        # ---- 标题：程序名 + 强调色版本
        if stripped.startswith("#"):
            flush()
            title = stripped.lstrip("#").strip().replace("**", "")
            m = re.match(r"^(.*\S)\s+(\d[\w.\-+]*)$", title)
            if m:
                out.append(
                    f'<p style="margin:0;font-size:19px;font-weight:600;color:{ink}">'
                    f'{html.escape(m.group(1))} '
                    f'<span style="color:{acc}">{html.escape(m.group(2))}</span></p>')
            else:
                out.append(f'<p style="margin:0;font-size:19px;font-weight:600;color:{ink}">'
                           f'{html.escape(title)}</p>')
            subtitle_done = False
            i += 1
            continue

        # ---- 小节标题（后面可能跟着普通行 → 合并同段）
        m = re.match(r"^\*\*(.+?)\*\*$", stripped)
        if m:
            flush()
            head = html.escape(m.group(1))
            j = i + 1
            if j < n and not lines[j].strip():
                j += 1                      # 只跳过一个空行
            follow: List[str] = []
            while j < n:
                nxt = lines[j].rstrip()
                if not nxt.strip():
                    break
                if nxt.strip().startswith(("#", "- ")) or (
                        nxt.strip().startswith("**") and nxt.strip().endswith("**")):
                    break
                follow.append(nxt.strip())
                j += 1
            if follow:
                body = "<br>".join(esc(x) for x in follow)
                out.append(f'<p style="margin:12px 0 0 0;font-size:12px;color:{ink}">'
                           f'<b>{head}</b><br>{body}</p>')
                i = j
            else:
                out.append(f'<p style="margin:12px 0 0 0;font-size:12px;font-weight:600;'
                           f'color:{ink}">{head}</p>')
                i += 1
            list_started = False
            continue

        # ---- 圆点条目（强调色圆点 + 悬挂缩进，回行与文字对齐）
        if stripped.startswith("- "):
            flush()
            item = esc(stripped[2:])
            margin_top = 0 if list_started else 12
            out.append(
                f'<p style="margin:{margin_top}px 0 0 40.5px;text-indent:-9.2px;'
                f'font-size:12px;color:{ink}">'
                f'<span style="color:{acc}">• </span>{item}</p>')
            list_started = True
            i += 1
            continue

        # ---- 普通行（© 开头的行 → 整块按页脚处理）
        if stripped.startswith("© "):
            footer_block = True
        pending.append(stripped)
        i += 1

    flush()

    head = ('<body style="font-family:\'Microsoft YaHei UI\',\'Microsoft YaHei\',sans-serif; '
            f'font-size:12px;color:{ink}; margin:0">')
    return head + "".join(out) + "</body>"


# --------------------------------------------------------------------------- 邮箱胶囊
class EmailPill(QWidget):
    """邮箱胶囊：唯一复制入口。

    结构（自绘，不用 QPushButton —— 按钮自绘样式会把图标压到文字上）：
        [邮件图标 13px][邮箱文字]  ← 胶囊本体
    点击后：胶囊底色→强调浅底、边框→强调色、文字→强调色（文字内容不变），
    胶囊**右侧**出现「已复制到剪贴板」，1.6 秒后自动消失（规范 §八）。
    """

    HINT_MS = 1600

    copied = pyqtSignal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        # 自绘样式（圆角底 + 边框）要靠这个属性才画得出来
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)

        lay = QHBoxLayout(self)
        lay.setContentsMargins(8, 3, 12, 3)
        lay.setSpacing(6)

        self._icon = QLabel(self)
        self._icon.setPixmap(icons.pixmap_hi("mail", Theme.accent, 13))
        self._icon.setFixedSize(13, 13)
        self._icon.setScaledContents(True)   # 2x 位图缩放填充，任何缩放比都不裁切
        lay.addWidget(self._icon)

        self._text = QLabel(EMAIL, self)
        self._text.setStyleSheet(f"color: {INK}; font-size: 11.5px; background: transparent;")
        lay.addWidget(self._text)

        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self.reset)
        self._normal()

    # ------------------------------------------------------------------ 状态
    def _normal(self):
        # 圆角半径不能超过高度的一半（胶囊高 21px）：超了 Qt 会直接画成直角
        self.setStyleSheet(
            f"EmailPill {{ background:{SURFACE}; border:1px solid {LINE}; border-radius:10px; }}"
            f"EmailPill:hover {{ border-color:{Theme.accent}; }}")
        self._text.setStyleSheet(f"color: {INK}; font-size: 11.5px; background: transparent;")
        self._icon.setPixmap(icons.pixmap_hi("mail", Theme.accent, 13))

    def _copied(self):
        self.setStyleSheet(
            f"EmailPill {{ background:{Theme.accent_soft}; border:1px solid {Theme.accent};"
            f" border-radius:10px; }}")
        self._text.setStyleSheet(f"color: {Theme.accent}; font-size: 11.5px; background: transparent;")
        self._icon.setPixmap(icons.pixmap_hi("mail", Theme.accent, 13))

    def reset(self):
        self._normal()

    # ------------------------------------------------------------------ 交互
    def mousePressEvent(self, event):  # noqa: N802
        clipboard = QGuiApplication.clipboard()
        clipboard.setText(EMAIL)
        # 与 ComicConverter 一致：复制失败要明确提示，而不是装作成功
        if clipboard.text().strip() != EMAIL.strip():
            self._normal()
            self.copied.emit("复制失败，请手动选中邮箱文字复制")
            self._timer.start(self.HINT_MS)
            return

        self._copied()
        self.copied.emit("已复制到剪贴板")
        self._timer.start(self.HINT_MS)


# --------------------------------------------------------------------------- 对话框
class AboutDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("关于 " + APP_NAME)
        # 标题栏用程序 logo（规范 §八：内容框里不画图标，图标留给标题栏）
        logo = icons.app_icon()
        if not logo.isNull():
            self.setWindowIcon(logo)
        self.setWindowFlag(Qt.WindowType.WindowContextHelpButtonHint, False)
        self.setSizeGripEnabled(False)

        # 客户区底色与 DWM 标题栏同色（WINDOW_BG），不留灰白接缝；内容卡片用白底浮起
        self.setStyleSheet(f"QDialog {{ background: {WINDOW_BG}; }}")

        outer = QVBoxLayout(self)
        outer.setContentsMargins(20, 20, 20, 16)
        outer.setSpacing(12)

        # ---- ① 内容卡片
        card = QFrame()
        card.setObjectName("aboutCard")
        card.setStyleSheet(
            f"#aboutCard {{ background: {SURFACE}; border: 1px solid {LINE}; border-radius: 8px; }}")
        card_lay = QVBoxLayout(card)
        card_lay.setContentsMargins(14, 20, 14, 26)   # 上下留白放内边距里
        card_lay.setSpacing(0)

        self.browser = QTextBrowser()
        self.browser.setFrameShape(QFrame.Shape.NoFrame)
        self.browser.setStyleSheet(
            f"QTextBrowser {{ background: transparent; border: none; color: {INK}; }}")
        self.browser.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.browser.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.browser.setOpenExternalLinks(False)
        self.browser.setReadOnly(True)
        # 文本框里不要出现光标（与 ComicConverter 的 IsDocumentEnabled=False 同效果）
        self.browser.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        # 正文必须可选中、可复制（规范 §七）
        self.browser.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse | Qt.TextInteractionFlag.TextSelectableByKeyboard)
        markdown = _about_markdown()
        self.browser.setHtml(render_html(markdown))
        lines = [re.sub(r'^[#\-\s]+|\*\*', '', line)
                 for line in _substitute(markdown).splitlines()]
        lines.extend([APP_NAME + ' ' + version_string(), AUTHOR + '  ' + EMAIL])
        self.setFixedWidth(content_width(self, lines, 100, 280))
        card_lay.addWidget(self.browser)
        outer.addWidget(card)

        # ---- ② 联系条
        contact = QFrame()
        contact.setStyleSheet("background: #FAFAFA; border-radius: 8px;")
        c_lay = QHBoxLayout(contact)
        c_lay.setContentsMargins(14, 9, 14, 9)
        c_lay.setSpacing(14)
        author = QLabel(f"作者　{AUTHOR}")
        author.setStyleSheet(f"color: {INK}; font-size: 12px;")
        c_lay.addWidget(author)
        self.pill = EmailPill()
        c_lay.addWidget(self.pill)
        # 复制反馈：胶囊**右侧**独立的一行文字（规范 §八），1.6 秒后自动消失
        self.lbl_copy_hint = QLabel("")
        self.lbl_copy_hint.setStyleSheet(f"color: {Theme.accent}; font-size: 11px;")
        self.lbl_copy_hint.setVisible(False)
        c_lay.addWidget(self.lbl_copy_hint)
        c_lay.addStretch(1)
        self.pill.copied.connect(self._show_copy_hint)
        outer.addWidget(contact)

        # ---- ③ 按钮栏：只有一个「关闭」（与 ComicConverter 同：MinWidth 88、默认按钮）
        btn_row = QHBoxLayout()
        btn_row.addStretch(1)
        close = QPushButton("关闭")
        close.setProperty("role", "primary")
        close.setDefault(True)
        close.setAutoDefault(True)
        close.setMinimumWidth(88)
        close.clicked.connect(self.accept)
        btn_row.addWidget(close)
        outer.addLayout(btn_row)

        self._fit_height()

    # ------------------------------------------------------------------ 复制反馈
    def _show_copy_hint(self, text: str):
        """胶囊右侧出现提示文字，1.6 秒后自动消失（规范 §八）。"""
        self.lbl_copy_hint.setText(text)
        self.lbl_copy_hint.setVisible(True)
        self.lbl_copy_hint.adjustSize()
        QTimer.singleShot(EmailPill.HINT_MS, lambda: self.lbl_copy_hint.setVisible(False))

    # ------------------------------------------------------------------ 高度拟合
    def _fit_height(self):
        """按富文本真实高度定窗口高（不用 SizeToContent，也不写死高度）。"""
        width = self.width() - 40 - 28
        doc = self.browser.document()
        doc.setTextWidth(width)
        card_h = int(doc.size().height()) + 2

        total = (20 + card_h + 40            # 上边距 + 卡片（含内边距）+ 卡片下留白
                 + 12 + 36 + 12              # 联系条
                 + 32 + 16)                  # 按钮栏 + 下边距
        screen = self.screen().availableGeometry() if self.screen() else None
        if screen:
            cap = int(screen.height() * 0.9)
            if total > cap:
                card_h = max(60, card_h - (total - cap))
                total = cap
                self.browser.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
            else:
                self.browser.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.browser.setFixedHeight(card_h)
        self.setFixedHeight(total)

    def showEvent(self, event):  # noqa: N802
        # 复校一轮：有些字体在首次布局后才确定行高
        super().showEvent(event)
        QTimer.singleShot(0, self._fit_height)
        # 标题栏与主窗口同一套 DWM 定制（规范 §七.2）
        from clipsync_win.dwm import apply_dwm_titlebar

        apply_dwm_titlebar(self)
