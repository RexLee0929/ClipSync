"""主程序自绘对话框基类（《程序本体设计规范》§七）。

为什么要有这个基类：
    §七.4 明确要求「抽一个对话框基类，禁止各处 `new Window`」——
    不然每个对话框各写各的样式，最后必然长得都不一样。

规格（§七.2，逐条落地）：
    * **原生标题栏** + 与主窗口同一套 DWM 定制（caption = 内容区底色、圆角、边框色、文字色）。
      不用 `WindowStyle=None` 自绘假标题栏 —— 主窗口是原生标题栏，对话框也必须原生，
      否则一大一小两种标题。
    * 配色全部走派生色（theme.Theme），语义色只有两个固定值：
      错误 `#C42B1C`、警告 `#9D5D00`。
    * 字体整窗 `Microsoft YaHei UI`，正文 12px。
    * 宽度按内容拟合并受屏幕限制；内容过长时可滚动。
    * `Owner` = 主窗口 + 居中在 owner 上；`ShowInTaskbar=false`。
    * 按钮右下角横排、最多两个：主按钮强调色底白字（悬停不变色、按下加深），
      次按钮白底 1px 边框。`Esc` = 次按钮，`Enter` = 主按钮。
    * 图标：左侧统一 24 栅格线性描边；信息、警告、询问使用 14px，错误使用 24px。

文案规矩（§七.3）：标题说事（不许拿「提示/错误/警告」当标题），
正文三行以内（发生了什么 + 影响什么 + 下一步），主按钮是动词短语。
"""

from __future__ import annotations

from typing import Optional

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QGuiApplication, QKeySequence, QShortcut, QTextOption
from PyQt6.QtWidgets import (
    QDialog, QFrame, QHBoxLayout, QLabel, QLineEdit, QPushButton, QScrollArea, QTextEdit, QVBoxLayout, QWidget,
)

from clipsync_win import icons
from clipsync_win.theme import ERROR, INK, LINE, SURFACE, WARN, WINDOW_BG, Theme

#: 语义色（规范里唯一允许写死的两个值，不参与派生；**一处定义**在 theme.py）
WARNING = WARN

# 12px 正文约 45 个汉字后折行，避免过长阅读行。
READ_LIMIT = 540


def content_width(widget, lines, padding, minimum=180):
    metrics = widget.fontMetrics()
    natural = max((metrics.horizontalAdvance(line) for text in lines
                   for line in text.splitlines()), default=0)
    screen = widget.screen() or QGuiApplication.primaryScreen()
    cap = screen.availableGeometry().width() - 40 if screen else READ_LIMIT + padding
    return min(max(minimum, min(natural, READ_LIMIT) + padding), cap)


class DialogBase(QDialog):
    """所有自绘对话框的基类：统一 DWM、字体、按钮、居中、高度拟合。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowFlag(Qt.WindowType.WindowContextHelpButtonHint, False)
        self.setModal(True)
        # 不抢焦点：打开时焦点不要落在正文或按钮上
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)

    def fit_form_width(self):
        self.setMinimumWidth(0)
        self.setMaximumWidth(16777215)
        self.layout().invalidate()
        labels = [w for w in self.findChildren(QLabel) if w.text()]
        lines = [w.text() for w in labels]
        screen = self.screen() or QGuiApplication.primaryScreen()
        cap = screen.availableGeometry().width() - 40 if screen else 800
        for label in labels:
            if label.fontMetrics().horizontalAdvance(label.text()) + 80 > cap:
                label.setWordWrap(True)
        natural = self.layout().sizeHint().width()
        self.setFixedWidth(min(cap, max(natural, content_width(self, lines, 60))))

    def fit_form_screen(self):
        self.fit_form_width()
        screen = self.screen() or QGuiApplication.primaryScreen()
        area = screen.availableGeometry() if screen else None
        if not area:
            return
        cap_w, cap_h = max(1, area.width() - 40), max(1, area.height() - 80)
        layout = self.layout()
        layout.activate()
        if layout.sizeHint().width() <= cap_w and layout.sizeHint().height() <= cap_h:
            self.adjustSize()
            return
        # 表单整体滚动，保留原布局和输入控件，避免窄屏强制挤压。
        shell = QWidget()
        inner = QVBoxLayout(shell)
        inner.setContentsMargins(0, 0, 0, 0)
        while layout.count():
            item = layout.takeAt(0)
            inner.addItem(item)
        def reparent_widgets(box):
            for index in range(box.count()):
                item = box.itemAt(index)
                if item.widget() is not None:
                    item.widget().setParent(shell)
                elif item.layout() is not None:
                    reparent_widgets(item.layout())
        reparent_widgets(inner)
        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        shell.setMinimumSize(inner.sizeHint())
        scroll.setWidget(shell)
        layout.addWidget(scroll)
        self._form_scroll = scroll
        self.setFixedWidth(min(cap_w, max(180, layout.sizeHint().width())))
        self.setFixedHeight(min(cap_h, max(140, shell.sizeHint().height() + 36)))

    # ------------------------------------------------------------------ 结构
    def build(self, title: str, body: str = "", icon: str = "", semantic: str = "",
              buttons: tuple = (), body_widget: Optional[QWidget] = None):
        """搭出「图标 + 标题 / 正文 / 按钮栏」三段结构。

        buttons = ((文字, 角色, 回调), …)，角色取 "primary" / "secondary"。
        """
        outer = QVBoxLayout(self)
        outer.setContentsMargins(22, 20, 22, 16)
        outer.setSpacing(12)

        # ---- ① 头部：可选图标 + 标题
        head = QHBoxLayout()
        head.setSpacing(10)
        if icon:
            color = semantic or INK
            size = 14 if icon in ("info", "warning", "question") else 24
            lbl_icon = QLabel()
            lbl_icon.setPixmap(icons.pixmap_hi(icon, color, size))
            lbl_icon.setFixedSize(size, size)
            lbl_icon.setScaledContents(True)   # 2x 位图缩放填充，真机不裁切
            head.addWidget(lbl_icon, 0, Qt.AlignmentFlag.AlignTop)
        lbl_title = QLabel(title)
        lbl_title.setProperty("role", "strong")
        lbl_title.setWordWrap(True)
        head.addWidget(lbl_title, 1)
        outer.addLayout(head)

        # ---- ② 正文（可选，可以换成任意内容面板）
        if body_widget is not None:
            outer.addWidget(body_widget)
        elif body:
            lbl_body = QTextEdit()
            lbl_body.setReadOnly(True)
            lbl_body.setFrameShape(QFrame.Shape.NoFrame)
            lbl_body.setStyleSheet(f"background: transparent; color: {INK};")
            lbl_body.setWordWrapMode(QTextOption.WrapMode.WrapAnywhere)
            lbl_body.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            lbl_body.setPlainText(body)
            outer.addWidget(lbl_body)

        outer.addStretch(1)

        # ---- ③ 按钮栏：右下角横排，最多两个
        row = QHBoxLayout()
        row.addStretch(1)
        self._buttons = []
        for text, role, cb in buttons:
            b = QPushButton(text)
            b.setProperty("role", "secondary" if role == "auxiliary" else role)
            b.setMinimumWidth(88)
            b.setDefault(role == "primary")
            b.setAutoDefault(role == "primary")
            b.clicked.connect(cb)
            row.addWidget(b)
            self._buttons.append((b, role))
        outer.addLayout(row)

        # Esc = 次按钮，Enter = 主按钮
        secondary = next((b for b, r in self._buttons if r == "secondary"), None)
        if secondary is not None:
            QShortcut(QKeySequence(Qt.Key.Key_Escape), self,
                      activated=secondary.click)
        primary = next((b for b, r in self._buttons if r == "primary"), None)
        danger = next((b for b, r in self._buttons if r == "danger"), None)
        if danger is not None and secondary is not None:
            secondary.setAutoDefault(True)
            secondary.setDefault(True)
            secondary.setFocus(Qt.FocusReason.OtherFocusReason)

        # 客户区底色 = 标题栏 DWM 底色（WINDOW_BG）。之前写 SURFACE（纯白），
        # 与 DWM 标题栏 #F3F3F3 之间会有一条灰白接缝（规范 §七.2）。
        self.setStyleSheet(f"QDialog {{ background: {WINDOW_BG}; }}")

        lines = [title, body] + [text for text, _, _ in buttons]
        button_width = sum(b.sizeHint().width() for b, _ in self._buttons) + 60
        widget_width = body_widget.sizeHint().width() + 44 if body_widget else 0
        self.setFixedWidth(content_width(self, lines, 70, max(180, button_width, widget_width)))
        if body and body_widget is None:
            screen = self.screen() or QGuiApplication.primaryScreen()
            max_body = max(40, screen.availableGeometry().height() - 220) if screen else 500
            lbl_body.document().setTextWidth(max(1, self.width() - 52))
            body_height = int(lbl_body.document().size().height()) + 6
            lbl_body.setFixedHeight(min(body_height, max_body))
        self.layout().activate()
        # 高度按内容拟合并锁死
        self.adjustSize()
        screen = self.screen() or QGuiApplication.primaryScreen()
        cap_h = max(1, screen.availableGeometry().height() - 80) if screen else 700
        height = max(self.sizeHint().height(), 140)
        if height > cap_h:
            shell = QWidget()
            inner = QVBoxLayout(shell)
            inner.setContentsMargins(0, 0, 0, 0)
            while outer.count() > 1:
                inner.addItem(outer.takeAt(0))
            def reparent(box):
                for i in range(box.count()):
                    item = box.itemAt(i)
                    if item.widget() is not None:
                        item.widget().setParent(shell)
                    elif item.layout() is not None:
                        reparent(item.layout())
            reparent(inner)
            inner.activate()
            shell.setMinimumSize(inner.sizeHint())
            scroll = QScrollArea(self)
            scroll.setWidgetResizable(True)
            scroll.setWidget(shell)
            outer.insertWidget(0, scroll, 1)
            self._body_scroll = scroll
            self.setFixedHeight(cap_h)
        else:
            self.setFixedHeight(height)

    # ------------------------------------------------------------------ DWM
    def showEvent(self, event):  # noqa: N802
        super().showEvent(event)
        # 对话框标题栏要和主窗口同一套 DWM 定制（§四 / §七.2）
        from clipsync_win.dwm import apply_dwm_titlebar

        apply_dwm_titlebar(self)


# --------------------------------------------------------------------------- 便捷入口
def info(parent, title: str, body: str, icon: str = "info") -> None:
    """说明类提示（宽 560）。确认按钮 = 「关闭」。"""
    dlg = DialogBase(parent)
    dlg.build(title, body, icon=icon,
              buttons=(("关闭", "primary", dlg.accept),))
    dlg.exec()


def error(parent, title: str, body: str, *, log_path: str = "") -> None:
    """错误提示；提供日志路径时可打开日志。"""
    dlg = DialogBase(parent)
    buttons = (("关闭", "primary", dlg.accept),)
    if log_path:
        from clipsync_win import logging_setup
        buttons += (("打开日志", "auxiliary", lambda: logging_setup.open_path(log_path)),)
    dlg.build(title, body, icon="error", semantic=ERROR, buttons=buttons)
    dlg.exec()


def warn(parent, title: str, body: str) -> None:
    """警告提示（图标橙色）。"""
    dlg = DialogBase(parent)
    dlg.build(title, body, icon="warning", semantic=WARNING,
              buttons=(("关闭", "primary", dlg.accept),))
    dlg.exec()


def confirm(parent, title: str, body: str, ok_text: str = "确定",
            danger: bool = False) -> bool:
    """确认类（宽 420）。返回 True = 点了主按钮。

    danger=True 时主按钮用语义色红（规范 §七.3：危险操作默认焦点落在次按钮）。
    """
    dlg = DialogBase(parent)
    dlg.build(title, body, icon="question",
              semantic=ERROR if danger else "",
              buttons=((ok_text, "danger" if danger else "primary", dlg.accept),
                       ("取消", "secondary", dlg.reject)))
    return dlg.exec() == QDialog.DialogCode.Accepted


def form(parent, title: str, fields: list, ok_text: str = "确定") -> Optional[dict]:
    """带表单的对话框（宽 640）。

    fields = [(标签, 默认值, 是否密码), …]
    返回 {标签: 值}；用户取消返回 None。
    """
    dlg = DialogBase(parent)
    panel = QWidget()
    lay = QVBoxLayout(panel)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.setSpacing(10)
    editors = {}
    for label, default, secret in fields:
        row = QHBoxLayout()
        row.setSpacing(10)
        lbl = QLabel(label)
        lbl.setFixedWidth(96)
        row.addWidget(lbl)
        ed = QLineEdit(default or "")
        if secret:
            ed.setEchoMode(QLineEdit.EchoMode.Password)
        row.addWidget(ed, 1)
        lay.addLayout(row)
        editors[label] = ed
    dlg.build(title, body_widget=panel,
              buttons=((ok_text, "primary", dlg.accept),
                       ("取消", "secondary", dlg.reject)))
    if dlg.exec() != QDialog.DialogCode.Accepted:
        return None
    return {k: v.text() for k, v in editors.items()}
