"""程序本体设计规范（§一/§二/§五/§六/§七）的回归测试。

    .venv/Scripts/python.exe tests/ui_design_test.py

不需要真实桌面（offscreen），只断言「规范里写死的那些硬指标」：
标题 = 程序名 + 版本号、菜单数据表结构、状态栏只放运行时状态、
关于框按内容适配且文案走 ABOUT.md 占位符、配色由图标派生且同图标结果稳定。
"""

from __future__ import annotations

import ast
import os
import sys
import tempfile
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_TMP = tempfile.mkdtemp(prefix="clipsync-uid-")
os.environ["CLIPSYNC_CONFIG_DIR"] = os.path.join(_TMP, "config")
os.environ["CLIPSYNC_DATA_DIR"] = os.path.join(_TMP, "data")

sys.path.insert(0, os.path.join(ROOT, "client"))
sys.path.insert(0, os.path.join(ROOT, "client", "windows"))

from PyQt6.QtCore import Qt  # noqa: E402
from PyQt6.QtGui import QColor, QFont, QFontDatabase, QPixmap  # noqa: E402
from PyQt6.QtWidgets import QApplication  # noqa: E402

from clipsync_win import icons, menu, theme  # noqa: E402
from clipsync_win.about import EmailPill, render_html  # noqa: E402
from clipsync_win.ui import HistoryWindow  # noqa: E402
from clipsync_win.version import APP_NAME, AUTHOR, EMAIL, version_string  # noqa: E402

PASS, FAIL = [], []


def check(cond, msg):
    (PASS if cond else FAIL).append(msg)
    print(("  [OK]   " if cond else "  [FAIL] ") + msg)


class _Stub:
    def __init__(self):
        self.settings = type("S", (), {
            "minimize_to_tray": True, "thumbnails": True, "auto_upload": False,
            "start_mode": "silent", "storage_root": "", "default_ttl": 86400})()

    def __getattr__(self, name):
        return lambda *a, **k: None


def test_auto_sync_settings():
    import json
    from unittest.mock import Mock, patch
    from clipsync_win.config import Settings
    from clipsync_win.ui import SettingsDialog

    path = os.path.join(_TMP, "auto-receive-config.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"auto_upload": True}, f)

    class Controller:
        client = None

        def __init__(self, settings):
            self.settings = settings
            self.settings_path = path

        def save_settings(self):
            self.settings.save(path)

        def __getattr__(self, name):
            return lambda *args, **kwargs: None

    clipboard = Mock()
    with patch("clipsync_win.config.Settings.apply_paths"), \
         patch("clipsync_win.registry.is_autostart_enabled", return_value=False), \
         patch("clipsync_win.registry.sync_autostart", return_value="off"), \
         patch("PyQt6.QtGui.QGuiApplication.clipboard", return_value=clipboard):
        settings = Settings.load(path)
        check(not Settings().auto_sync and not settings.auto_sync,
              "新配置及旧配置默认关闭自动接收")
        ctl = Controller(settings)
        dlg = SettingsDialog(None, settings, ctl)
        from PyQt6.QtWidgets import QLabel
        hints = [label.text() for label in dlg.tabs.widget(1).findChildren(QLabel)]
        check(not dlg.cb_auto_sync.isChecked() and dlg.cb_auto.isChecked()
              and any("自动写入本机剪贴板" in text and "可能覆盖现有内容" in text for text in hints),
              "同步页默认关闭并提示剪贴板覆盖，与自动上传独立")
        dlg.cb_auto_sync.setChecked(True)
        dlg.accept()
        settings = Settings.load(path)
        check(settings.auto_sync and settings.auto_upload, "开启自动接收后保存并重新加载")
        dlg = SettingsDialog(None, settings, Controller(settings))
        check(dlg.cb_auto_sync.isChecked(), "重新打开设置时显示已开启")
        dlg.cb_auto.setChecked(False)
        check(dlg.cb_auto_sync.isChecked(), "关闭自动上传不影响自动接收")
        dlg.cb_auto_sync.setChecked(False)
        dlg.accept()
        settings = Settings.load(path)
        check(not settings.auto_sync and not settings.auto_upload, "关闭自动接收后保存并重新加载")
        dlg = SettingsDialog(None, settings, Controller(settings))
        check(not dlg.cb_auto_sync.isChecked(), "重新打开设置时显示已关闭")
        dlg.close()
        check(not clipboard.called and not clipboard.method_calls, "配置及界面操作不触碰剪贴板")


def main():
    app = QApplication([])
    test_auto_sync_settings()
    for p in ("C:/Windows/Fonts/msyh.ttc", "C:/Windows/Fonts/msyhbd.ttc"):
        try:
            QFontDatabase.addApplicationFont(p)
        except Exception:
            pass
    app.setFont(QFont("Microsoft YaHei UI", 9))

    print("\n[A] 窗口骨架（§二）")
    win = HistoryWindow(_Stub())
    check(win.windowTitle() == f"{APP_NAME} {version_string()}",
          f"标题 = 程序名 + 空格 + 版本号：{win.windowTitle()}")
    check(win.menuBar() is not None and len(win.menuBar().actions()) == 5,
          "有菜单栏，且是五个一级菜单")
    qss = theme.Theme.stylesheet()
    check("QStatusBar" in qss, f"状态栏有独立样式（底 {theme.STATUS_BG} + 上边线 {theme.STATUS_LINE}）")
    win.show()
    app.processEvents()
    check(win.statusBar().height() == 26, f"状态栏高度正好 26px（实际 {win.statusBar().height()}）")
    # 四段式：菜单栏 + 唯一 central 内容区 + 状态栏
    check(win.centralWidget() is not None, "内容区存在（吃掉剩余高度）")
    from unittest.mock import patch
    calls = []
    with patch("clipsync_win.ui.dialog.confirm", return_value=False) as confirm:
        win.request_cache_confirmation(lambda: calls.append("clear"))
        args, kwargs = confirm.call_args
        check(not calls and args[0] is win and "缓存" in args[2] and "剪贴板" in args[2]
              and kwargs["danger"], "清缓存使用危险确认弹窗，取消不执行")
    def confirm_cache(*args, **kwargs):
        win.request_cache_confirmation(lambda: calls.append("duplicate"))
        return True
    with patch("clipsync_win.ui.dialog.confirm", side_effect=confirm_cache) as confirm:
        win.request_cache_confirmation(lambda: calls.append("clear"))
        check(calls == ["clear"] and confirm.call_count == 1 and not win._cache_confirming,
              "确认清缓存只执行一次，弹窗期间不叠加请求")
    with patch("clipsync_win.ui.dialog.confirm", side_effect=RuntimeError("test")):
        try:
            win.request_cache_confirmation(lambda: calls.append("error"))
        except RuntimeError:
            pass
        check(not win._cache_confirming and calls == ["clear"], "清缓存确认异常后恢复可用")
    actions = []
    with patch("clipsync_win.ui.dialog.confirm", return_value=False) as confirm:
        win.request_history_confirmation(lambda: actions.append("clear"))
        args, kwargs = confirm.call_args
        check(not actions and "服务器" in args[2] and "全部" in args[2]
              and "不限于当前可见列表" in args[2] and "无法恢复" in args[2] and kwargs["danger"],
              "清空历史使用危险确认弹窗，取消不执行")
    with patch("clipsync_win.ui.dialog.confirm", return_value=True):
        win.request_history_confirmation(lambda: actions.append("clear"))
        check(actions == ["clear"], "确认清空历史执行一次")
    original_selected_id = win.selected_id
    win.selected_id = lambda: "first"
    def changed_selection(*args, **kwargs):
        win.selected_id = lambda: "second"
        win._on_selection()
        win.selected_id = lambda: "first"
        return True
    with patch("clipsync_win.ui.dialog.confirm", side_effect=changed_selection), \
         patch.object(win.controller, "flash") as flash:
        win.request_history_confirmation(lambda: actions.append("delete"), "first")
        check(actions == ["clear"] and flash.call_count == 1
              and "已取消" in flash.call_args.args[0] and "重试" in flash.call_args.args[0],
              "确认期间选中项改变不执行删除并提示重试")
    win.selected_id = lambda: "first"
    def refreshed_rows(*args, **kwargs):
        win.set_rows([], {"changed": None})
        return True
    with patch("clipsync_win.ui.dialog.confirm", side_effect=refreshed_rows), \
         patch.object(win.controller, "flash") as flash:
        win.request_history_confirmation(lambda: actions.append("delete"), "first")
        check(actions == ["clear"] and flash.call_count == 1
              and flash.call_args.kwargs["level"] == "warn" and "重试" in flash.call_args.args[0],
              "确认期间列表刷新不执行删除并提示重试")
    def cancel_after_refresh(*args, **kwargs):
        win.set_rows([], {"changed-again": None})
        return False
    with patch("clipsync_win.ui.dialog.confirm", side_effect=cancel_after_refresh), \
         patch.object(win.controller, "flash") as flash:
        win.request_history_confirmation(lambda: actions.append("delete"), "first")
        check(actions == ["clear"] and not flash.called,
              "刷新期间主动取消不执行删除，也不提示过期")
    with patch("clipsync_win.ui.dialog.confirm", return_value=True) as confirm:
        win.request_history_confirmation(lambda: actions.append("delete"), "first")
        check(actions == ["clear", "delete"] and confirm.call_args.kwargs["danger"],
              "确认删除选中项执行一次")
    win.selected_id = original_selected_id
    check(win.findChildren(type(win).__mro__[0]) is not None, "窗口对象正常")

    print("\n[B] 状态栏只放运行时状态（§六）")
    win.set_phase("就绪")
    win.set_params("自动上传 开")
    text = win.lbl_phase.text() + win.lbl_params.text()
    check("就绪" in win.lbl_phase.text(), "左侧是阶段")
    check("自动上传" in win.lbl_params.text(), "右侧是当前生效参数")
    for bad in (APP_NAME, version_string(), AUTHOR, EMAIL):
        check(bad not in text, f"状态栏不出现 {bad}")

    print("\n[C] 菜单是数据表 + 帮助只两项（§五.3）")
    tree = menu.build(EMAIL)
    titles = [t for t, _ in tree]
    check(len(tree) == 5, "五个一级菜单")
    check(all("(&" in t for t in titles),
          "助记符写法是「同步(&S)」而不是「&同步」")
    check("帮助(&H)" in titles, "有「帮助」这一栏（唯一硬性要求）")
    # 规范 §五.3：一级菜单是程序功能的投影，不是「文件/编辑/查看/工具」模板
    check(not any(t.startswith(("文件(&", "编辑(&", "查看(&")) for t in titles),
          "一级菜单用程序自己的词汇，不用「文件/编辑/查看」模板")
    check(any(t.startswith("同步(&") for t in titles), "有「同步」栏（剪贴板/文件上传）")
    help_items = [i for i in dict(tree)["帮助(&H)"] if not i.is_sep]
    check(len(help_items) == 2, f"帮助菜单只有两项（实际 {len(help_items)}）")
    check(help_items[0].command == menu.ABOUT, "第一项是「关于」")
    check(help_items[1].text == EMAIL and help_items[1].command == menu.COPY_EMAIL,
          "第二项直接显示作者邮箱，点了复制")
    names = [i.text for i in dict(tree)["工具(&T)"]]
    for must in ("打开配置目录", "打开数据目录", "打开日志目录"):
        check(must in names, f"工具菜单有「{must}」")
    check(not any("使用说明" in i.text for _, items in tree for i in items),
          "不提供「使用说明」窗口（文档归仓库）")
    # 规范 §五.3.3：菜单项必须落到真实操作
    check(all(i.command for _, items in tree for i in items if not i.is_sep),
          "每个菜单项都有命令 id（都能落到真实操作）")

    print("\n[D] 菜单勾选与界面双向同步（§五.4）")
    win.sync_checks(True, False, True)
    check(win.menu_builder.is_checked(menu.CHECK_AUTO) is True, "自动上传勾号已回填")
    check(win.menu_builder.is_checked(menu.CHECK_THUMB) is False, "缩略图勾号已回填")

    print("\n[E] 配色由图标派生（§三）")
    from clipsync_win.app import _app_icon

    theme.Theme.build(_app_icon())          # 与程序启动时同一路径
    check(theme.Theme.accent.startswith("#") and len(theme.Theme.accent) == 7,
          f"强调色是 6 位十六进制：{theme.Theme.accent}")
    expected = theme._hex(theme._hsl_to_rgb(theme.Theme.seed_h,
                                            min(theme.Theme.seed_s * 1.05, 0.95), 0.245))
    check(theme.Theme.accent == expected,
          "派生公式与规范一致：HSL(H, min(S·1.05,.95), .245)")
    # 同一个图标派生出同一个色；换种子（= 换图标）则整套跟着变
    h0, s0, a0 = theme.Theme.seed_h, theme.Theme.seed_s, theme.Theme.accent
    theme.Theme.apply(h0, s0)
    check(theme.Theme.accent == a0, "同一图标的派生结果稳定（不会每次启动换色）")
    theme.Theme.apply(0.02, 0.95)                 # 橙色种子
    check(theme.Theme.accent != a0, "换图标主色 → 整套配色跟着变，代码里没有写死品牌色")
    check(theme.Theme.accent == theme._hex(theme._hsl_to_rgb(0.02, min(0.95 * 1.05, 0.95), 0.245)),
          "橙色种子的派生值与公式一致")
    theme.Theme.apply(h0, s0)                     # 还原

    print("\n[F] 关于框（§七）")
    md = open(os.path.join(ROOT, "resources", "ABOUT.md"), encoding="utf-8").read()
    check("{" in md and "{NAME}" in md, "ABOUT.md 用占位符，不写字面量版本/作者")
    html = render_html(md)
    check(APP_NAME in html, "渲染后替换了程序名")
    check(version_string() in html, "渲染后替换了版本号")
    check(theme.Theme.accent in html, "版本号用强调色")
    check(AUTHOR in html, "渲染后替换了作者")
    check("©" in html and "11px" in html, "含 © 的段落降为 11px 页脚")
    check("Microsoft YaHei UI" in html, "整卡字体族 Microsoft YaHei UI")
    check("<ul" not in html, "圆点不用 ul（改用强调色 • 与悬挂缩进）")
    check("正文 <b>加粗</b> 继续" in render_html("## 标题\n\n正文 **加粗** 继续"),
          "行内加粗不引入换行")
    pill = EmailPill()
    check(pill._text.text() == EMAIL, "邮箱胶囊上的文字就是邮箱本身")
    # 复制反馈要出现在胶囊**右侧**（规范 §八），不能被父控件裁掉
    check(pill.copied is not None, "胶囊有复制反馈信号")
    from clipsync_win.about import AboutDialog

    dlg = AboutDialog()
    check(0 < dlg.width() <= app.primaryScreen().availableGeometry().width() - 40,
          "关于框宽度适配内容且不超屏幕")
    from unittest.mock import patch
    class ClipboardStub:
        value = ""
        def setText(self, value):
            self.value = value
        def text(self):
            return self.value
    with patch("clipsync_win.about.QGuiApplication.clipboard", return_value=ClipboardStub()):
        dlg.pill.mousePressEvent(None)
    app.processEvents()
    check(dlg.lbl_copy_hint.text() == "已复制到剪贴板",
          "点胶囊后右侧出现「已复制到剪贴板」")
    # 用 isVisibleTo(parent) 而不是 isVisible()：
    # 对话框本身没 show 时，isVisible() 对所有子控件都为 false（跟裁剪无关）
    check(dlg.lbl_copy_hint.isVisibleTo(dlg), "复制反馈是可见的（不是被父控件裁掉）")
    check(dlg.pill._text.text() == EMAIL, "胶囊里的邮箱文字内容不变（不换成「已复制」）")
    dlg.close()

    print("\n[G] 图标来自 Unified 素材（24 栅格 / 一张表 / 笔宽按尺寸算）")
    # 菜单和提示级别是数据表；其余字面引用通过语法树提取，避免匹配注释或字符串。
    from clipsync_win import menu as menumod

    src_dir = os.path.join(ROOT, "client", "windows", "clipsync_win")
    sources = {f: open(os.path.join(src_dir, f), encoding="utf-8").read()
               for f in os.listdir(src_dir) if f.endswith(".py")}
    src_all = "\n".join(sources.values())
    referenced = {it.icon for _t, items in menumod.build("a@b") for it in items if it.icon}
    referenced |= {it.icon for it in menumod.tray("a@b") if it.icon}
    referenced |= {v[0] for v in __import__("clipsync_win.toast", fromlist=["LEVELS"]).LEVELS.values()}
    scan_sources = dict(sources)
    for directory in ("tools", "tests"):
        for base, _dirs, files in os.walk(os.path.join(ROOT, directory)):
            for filename in files:
                if filename.endswith(".py"):
                    path = os.path.join(base, filename)
                    with open(path, encoding="utf-8") as source_file:
                        scan_sources[path] = source_file.read()
    for filename, source in scan_sources.items():
        for node in ast.walk(ast.parse(source, filename=filename)):
            if not isinstance(node, ast.Call):
                continue
            for kw in node.keywords:
                if kw.arg == "icon" and isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, str):
                    if kw.value.value:
                        referenced.add(kw.value.value)
            fn = node.func
            if (isinstance(fn, ast.Attribute) and isinstance(fn.value, ast.Name)
                    and fn.value.id == "icons" and fn.attr in {"icon", "pixmap", "pixmap_hi"}):
                value = node.args[0] if node.args else next(
                    (kw.value for kw in node.keywords if kw.arg == "name"), None)
                if isinstance(value, ast.Constant) and isinstance(value.value, str):
                    referenced.add(value.value)
    # 类型映射和对齐按钮以变量传给 icons，提取它们的数据源而非固定名单。
    ui_tree = ast.parse(sources["ui.py"])
    for node in ast.walk(ui_tree):
        if (isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "glyph_name"
                                                 for t in node.targets)
                and isinstance(node.value, ast.Call) and isinstance(node.value.func, ast.Attribute)
                and node.value.func.attr == "get" and isinstance(node.value.func.value, ast.Dict)):
            values = node.value.func.value.values + node.value.args[1:2]
            referenced.update(v.value for v in values
                              if isinstance(v, ast.Constant) and isinstance(v.value, str))
        if (isinstance(node, ast.For) and isinstance(node.target, ast.Tuple)
                and isinstance(node.iter, (ast.Tuple, ast.List))):
            for i, target in enumerate(node.target.elts):
                if isinstance(target, ast.Name) and target.id == "icon_name":
                    for row in node.iter.elts:
                        if isinstance(row, (ast.Tuple, ast.List)) and len(row.elts) > i:
                            value = row.elts[i]
                            if isinstance(value, ast.Constant) and isinstance(value.value, str):
                                referenced.add(value.value)
    missing = sorted(referenced - set(icons.TABLE))
    check(not missing, f"程序引用的图标键全部命中素材（缺：{missing}）")
    for name in sorted(icons.TABLE):
        pm = icons.pixmap(name, "#1B1B1B", 16, dpr=1.0)
        img = pm.toImage()
        ink = sum(img.pixelColor(x, y).alpha() > 8
                  for y in range(img.height()) for x in range(img.width()))
        check(isinstance(pm, QPixmap) and not pm.isNull() and ink >= 5,
              f"图标 {name} 有真实像素（alpha > 8：{ink}）")
    check(any(d.startswith("M") for d, _f in icons.TABLE["upload"]),
          "图标以 24 viewBox 路径存储（TABLE 只存几何）")

    # 笔宽只有 stroke_for 一处算（规范 §三.2）：16px→1.6、14px→1.8、13px→2.0、24px→1.4
    check(icons.stroke_for(16) == 1.575 and icons.stroke_for(14) == 1.8
          and round(icons.stroke_for(13), 2) == 1.94 and icons.stroke_for(24) == 1.4,
          "笔宽按尺寸算（16→1.6 / 14→1.8 / 13→2.0 / 24→1.4）")
    check("width=1.6" not in src_all and "width=2.2" not in src_all,
          "别处不再出现数字笔宽（统一走 stroke_for）")

    print("\n[H] 自绘对话框基类（§七.2 / §七.4）")
    from clipsync_win import dialog

    short_dialog = dialog.DialogBase()
    long_dialog = dialog.DialogBase()
    short_dialog.build("短标题")
    long_dialog.build("较长的标题用于验证对话框会随着实际文案的长度而自动调整宽度")
    check(long_dialog.width() > short_dialog.width(),
          "对话框宽度随文案长度调整，而不是依赖固定宽度档位")
    short_dialog.close()
    long_dialog.close()
    check(dialog.ERROR == "#C42B1C", "语义色错误 #C42B1C 是固定值")
    check(issubclass(dialog.DialogBase, __import__("PyQt6.QtWidgets",
                                                   fromlist=["QDialog"]).QDialog),
          "对话框有统一基类（禁止各处 new Window）")
    d = dialog.DialogBase(None)
    d.build("删除这条内容", "服务端上的密文会立即销毁，无法恢复。", icon="question",
            semantic=dialog.ERROR,
            buttons=(("删除", "danger", d.accept), ("取消", "secondary", d.reject)))
    check(0 < d.width() <= app.primaryScreen().availableGeometry().width() - 40,
          "对话框宽度适配内容且不超屏幕")
    roles = [b.property("role") for b in d.findChildren(__import__(
        "PyQt6.QtWidgets", fromlist=["QPushButton"]).QPushButton)]
    check("danger" in roles and "secondary" in roles, "按钮有主/次角色")
    from PyQt6.QtTest import QTest
    d.show()
    app.processEvents()
    QTest.keyClick(d, Qt.Key.Key_Return)
    check(d.result() != d.DialogCode.Accepted, "危险确认的 Enter 不执行删除")
    d.close()
    d2 = dialog.DialogBase()
    d2.build("删除内容", "不可恢复", buttons=(("删除", "danger", d2.accept),
                                                ("取消", "secondary", d2.reject)))
    d2.show()
    app.processEvents()
    QTest.keyClick(d2, Qt.Key.Key_Escape)
    check(d2.result() == d2.DialogCode.Rejected, "危险确认的 Esc 取消")
    d2.close()
    from clipsync_win import logging_setup
    from unittest.mock import patch
    def click_log(dlg):
        button = next(button for button, _ in dlg._buttons if button.text() == "打开日志")
        check(button.property("role") == "secondary" and
              f"background: {theme.SURFACE}; border: 1px solid {theme.CARD_BORDER}" in theme.Theme.stylesheet(),
              "日志按钮使用次按钮白底细边样式")
        button.click()
    with patch.object(logging_setup, "open_path") as open_log, \
         patch.object(dialog.DialogBase, "exec", click_log):
        dialog.error(None, "发生错误", "详情", log_path="test-error.log")
        check(open_log.call_count == 1 and open_log.call_args.args == ("test-error.log",),
              "错误框日志按钮调用日志路径且测试不打开文件")
    for key in (Qt.Key.Key_Escape, Qt.Key.Key_Return):
        captured = []
        def press_and_check(dlg):
            dlg.show()
            app.processEvents()
            QTest.keyClick(dlg, key)
            captured.append(not dlg.isVisible())
        with patch.object(logging_setup, "open_path") as open_log, \
             patch.object(dialog.DialogBase, "exec", press_and_check):
            dialog.error(None, "错误", "详情", log_path="test-error.log")
            check(captured == [True] and not open_log.called,
                  f"错误框 {key.name} 关闭且不打开日志")
    from PyQt6.QtCore import QRect
    class TinyScreen:
        def availableGeometry(self):
            return QRect(0, 0, 360, 300)
    long_dialog = dialog.DialogBase()
    with patch.object(long_dialog, "screen", return_value=TinyScreen()):
        long_dialog.build("错误", "很长的正文\n" * 100,
                          buttons=(("关闭", "primary", long_dialog.accept),))
    long_dialog.show()
    app.processEvents()
    scroll = getattr(long_dialog, "_body_scroll", None)
    from PyQt6.QtWidgets import QTextEdit
    body_edit = long_dialog.findChild(QTextEdit)
    check(long_dialog.height() <= 220 and body_edit is not None
          and body_edit.verticalScrollBar().maximum() > 0
          and long_dialog._buttons[0][0].isVisibleTo(long_dialog),
          "小屏长正文可滚动且关闭按钮可达")
    long_dialog.close()
    url = "https://example.invalid/" + "a" * 3000
    long_dialog = dialog.DialogBase()
    with patch.object(long_dialog, "screen", return_value=TinyScreen()):
        long_dialog.build("错误", url, buttons=(("关闭", "primary", long_dialog.accept),))
    long_dialog.show()
    app.processEvents()
    body_edit = long_dialog.findChild(QTextEdit)
    body_edit.verticalScrollBar().setValue(body_edit.verticalScrollBar().maximum())
    check(body_edit.toPlainText() == url and body_edit.verticalScrollBar().maximum() > 0
          and body_edit.verticalScrollBar().value() == body_edit.verticalScrollBar().maximum()
          and body_edit.horizontalScrollBar().maximum() == 0,
          "超长无空格 URL 原文保留、逐字换行且可滚到末尾")
    long_dialog.close()

    print("\n[I] 静音清单（§七.5）")
    import clipsync_win.app as appmod
    import clipsync_win.toast as toastmod

    src = open(os.path.join(ROOT, "client", "windows", "clipsync_win", "app.py"),
               encoding="utf-8").read()
    check(".showMessage(" not in src, "主程序不用托盘气泡 / 系统 Toast（会响铃）")
    check("QMessageBox" not in src, "主程序不用系统消息框")
    ui_src = open(os.path.join(ROOT, "client", "windows", "clipsync_win", "ui.py"),
                  encoding="utf-8").read()
    check("QMessageBox" not in ui_src and "QInputDialog" not in ui_src,
          "界面层不用系统消息框 / 系统输入框")
    check(hasattr(toastmod, "Toast"), "有自绘的无声提示窗")
    check(not hasattr(appmod, "QMessageBox"), "app 模块不再引用系统消息框")

    print("\n[J] 菜单几何（§五.1 / §十「图标位对齐要断言」）")
    from clipsync_win.menu_builder import Menu, MenuBuilder

    # 勾号位图在任何缩放比下都不能被裁：曾经用物理尺寸算缩放，
    # 150% 屏上路径被放大 1.5 倍越界，勾只剩右下角一小截（规范 §五.1 的勾就废了）
    cropped = []
    for dpr in (1.0, 1.25, 1.5, 2.0):
        pm = icons.pixmap("check", theme.Theme.accent, 14, dpr=dpr)
        img = pm.toImage()
        ink = [(x, y) for y in range(img.height()) for x in range(img.width())
               if img.pixelColor(x, y).alpha() > 40]
        if not ink:
            cropped.append(f"{dpr}: 空位图")
            continue
        x0, x1 = min(p[0] for p in ink), max(p[0] for p in ink)
        y0, y1 = min(p[1] for p in ink), max(p[1] for p in ink)
        left, right = x0, img.width() - 1 - x1
        top, bottom = y0, img.height() - 1 - y1
        if (x1 >= img.width() - 1 or y1 >= img.height() - 1
                or abs(left - right) > 2 or abs(top - bottom) > 2):
            cropped.append(f"{dpr}: 墨迹 x{x0}..{x1} y{y0}..{y1} / {img.width()}px")
    check(not cropped, "勾号位图在 100%/125%/150%/200% 下都不被裁切"
                       + (f"（{'; '.join(cropped)}）" if cropped else ""))

    from PyQt6.QtWidgets import QWidget

    holder = QWidget()
    # 弹层内边距来自全局样式表（QMenu 的 padding 5 + 1px 边框），
    # 程序启动时就是这套；不套样式表量出来的是「没有内边距」的假几何
    app.setStyleSheet(theme.Theme.stylesheet())
    builder = MenuBuilder(holder, lambda it: None)
    bar = builder.build()
    bar.resize(900, 30)
    bar.grab()                       # 触发一次布局，actionGeometry 才有真值
    lefts = set()
    for m in bar.findChildren(Menu):
        for act in m.actions():
            if act.isSeparator() or not act.isVisible():
                continue
            lefts.add(m.actionGeometry(act).x() + Menu._TEXT_X)
    check(lefts == {48}, f"所有菜单行文本左缘都是 48（实际 {sorted(lefts)}）")

    long_menu = Menu(holder)
    long_menu.setFixedWidth(240)
    long_action = long_menu.addAction("服务器名称" * 200)
    long_menu.show()
    app.processEvents()
    drawn = []
    original_draw = Menu._draw_item
    def capture_draw(menu, painter, action, rect):
        drawn.append((action, rect))
        return original_draw(menu, painter, action, rect)
    with patch.object(Menu, "_draw_item", capture_draw):
        long_menu.grab()
    actual = long_menu.actionGeometry(long_action)
    visible = next(rect for action, rect in drawn if action is long_action)
    text_x = visible.x() + Menu._TEXT_X
    available = max(0, visible.right() - text_x - 10)
    elided = long_menu.fontMetrics().elidedText(long_action.text(), Qt.TextElideMode.ElideRight, available)
    check(actual.right() > long_menu.rect().right() and visible.right() <= long_menu.rect().right()
          and elided.endswith("…") and long_menu.fontMetrics().horizontalAdvance(elided) <= available,
          "超宽服务器菜单项按可见边界省略")
    long_menu.close()

    from PyQt6.QtWidgets import QLineEdit, QVBoxLayout, QWidget
    events = []
    shortcut_host = QWidget()
    shortcut_layout = QVBoxLayout(shortcut_host)
    edit = QLineEdit()
    shortcut_layout.addWidget(edit)
    shortcut_builder = MenuBuilder(shortcut_host, lambda item: events.append(item.command))
    shortcut_layout.setMenuBar(shortcut_builder.build())
    shortcut_host.show()
    shortcut_host.activateWindow()
    edit.setFocus()
    app.processEvents()
    QTest.keyClick(edit, Qt.Key.Key_F5)
    app.processEvents()
    check(events == [menu.REFRESH], "子控件聚焦时 F5 只触发一次")
    other = QWidget()
    other.show()
    other.activateWindow()
    other.setFocus()
    app.processEvents()
    QTest.keyClick(other, Qt.Key.Key_F5)
    app.processEvents()
    check(events == [menu.REFRESH], "其他窗口聚焦时不触发主窗口快捷键")
    check(shortcut_builder.actions[menu.UPLOAD_CLIP].shortcut().isEmpty(),
          "上传只使用全局热键，不注册菜单快捷键")
    other.close()
    shortcut_host.close()

    # 托盘：扁平 + 条数受控（§五.6），且勾选项与主菜单同 group
    tray_items = menu.tray(EMAIL)
    check(not any(it.command == "" and not it.is_sep for it in tray_items),
          "托盘条目全部带命令 id（点下去执行真实操作）")
    check(sum(1 for it in tray_items if not it.is_sep) <= 8,
          "托盘只放常用几项，不搬整棵树")
    check(any(it.group == "auto" for it in tray_items),
          "托盘的可勾选项与主菜单同 group（状态一处真值）")

    print("\n[K] 提示条（§七.5 静音清单 + 样式对齐 OAIRouter）")
    from PyQt6.QtCore import Qt as _Qt

    from clipsync_win import toast as toastmod

    t = toastmod.Toast()
    t.set_text("已上传：文本 · 148 字节")
    check(toastmod.MIN_W <= t.width() <= toastmod.MAX_W,
          f"短文本卡片宽度落在 {toastmod.MIN_W}~{toastmod.MAX_W}（实际 {t.width()}）")
    h1 = t.height()
    t.set_text("这是一条很长的提示" * 6)
    check(t.width() <= toastmod.MAX_W and t.height() > h1,
          f"长文本折行而不撑破宽度（{t.width()}×{t.height()}）")
    # 提示条现在是主窗口里的子控件（浮层），不是 TopMost 窗口 ——
    # 独立窗口会压在资源管理器等其它程序上，用户明确不要
    from PyQt6.QtWidgets import QWidget as _QWidget

    host = _QWidget()
    host.resize(800, 600)
    t2 = toastmod.Toast(host)
    check(not t2.isWindow(), "提示条是程序内的子控件，不是独立窗口")
    check(not (t2.windowFlags() & _Qt.WindowType.WindowStaysOnTopHint),
          "不再带 WindowStaysOnTopHint（盖不住别的应用）")
    check(t2.testAttribute(_Qt.WidgetAttribute.WA_NoSystemBackground),
          "浮层不画背景，卡片之外露出父窗口内容（圆角自然）")
    check(t2.graphicsEffect() is not None, "淡入用透明度效果")
    t2.deleteLater()
    host.deleteLater()
    check(toastmod.LIFE_MS <= 5000 and toastmod.FADE_MS > 0, "自动消失 + 淡入")
    check(toastmod.GAP_S >= 1.0 and toastmod.DEDUPE_S >= 10.0, "限频去重（同一条不刷屏）")
    t.set_text("出错了", level="warn")
    check(t._level == "warn", "warn 用语义色警告图标")
    t.set_text("已复制邮箱：a@b.c")
    check(t._level == "info", "普通提醒用 info 图标（不再是「勾」，勾只留给真的完成了）")
    t.set_text("已上传", level="ok")
    check(t._level == "ok", "完成类用 ok 图标")
    t.close()

    # 两种落点：窗口看得见就贴窗口里，看不见（最小化到托盘）才退到右下角
    host2 = _QWidget()
    host2.resize(400, 300)
    host2.show()
    app.processEvents()
    toastmod.show("测试浮层", "info", owner=host2, force=True)
    app.processEvents()
    check(toastmod._OVERLAY is not None and toastmod._OVERLAY.parent() is host2,
          "主窗口可见 → 提示条是窗口内浮层")
    host2.hide()
    app.processEvents()
    toastmod.show("已最小化到托盘，双击托盘图标可重新打开", "info", owner=host2, force=True)
    app.processEvents()
    check(toastmod._CORNER is not None and toastmod._CORNER.isVisible(),
          "主窗口藏起来 → 退到屏幕右下角弹窗")
    check(toastmod._CORNER.isWindow(), "角落弹窗是独立窗口（否则贴不到屏幕角落）")
    toastmod._CORNER._dismiss()
    host2.close()

    print("\n[L] 设计令牌与另外三个程序对齐（ComicConverter / OAIRouter / txtFormat）")
    qss = theme.Theme.stylesheet()
    check('font-family: "%s"' % theme.FONT_FAMILY in qss and "font-size: %dpx" % theme.FONT_PX in qss,
          "全局字体 Microsoft YaHei UI / 12px")
    check("QPushButton {" in qss
          and "background: %s; border: 1px solid %s; border-radius: 4px;"
          % (theme.SURFACE, theme.CARD_BORDER) in qss,
          "次按钮：白底 + 1px 边 + 圆角 4")
    check('QPushButton[role="primary"]' in qss
          and "background: %s; border: none;" % theme.Theme.accent in qss,
          "主按钮：实心强调色、无边框")
    check('QFrame[role="card"]' in qss and "border-radius: 8px" in qss, "卡片圆角 8")
    check("QTableView {" in qss
          and "background: %s; border: 1px solid %s; border-radius: 6px;"
          % (theme.SURFACE, theme.LINE) in qss,
          "表格圆角 6")
    check("QCheckBox::indicator:checked" in qss
          and "background: %s; border-color: %s;" % (theme.Theme.accent, theme.Theme.accent) in qss,
          "复选框选中 = 实心强调色 + 白勾")
    check("background: %s" % theme.STATUS_BG in qss and theme.STATUS_BG == "#EEEEEE",
          "状态栏底色 #EEEEEE（比窗口底深一档）")
    check("QTabBar::tab:selected" in qss and "border-bottom: 2px solid" in qss,
          "标签页选中项有 2px 强调色下边线（不再是系统默认灰页签）")
    check(theme.MUTED == "#8A8A8A" and theme.LINE == "#E1E1E1",
          "中性色与另外三个程序同值（#8A8A8A / #E1E1E1）")
    # 曾经的翻车点：给 QWidget 设 background: transparent 会盖掉 QDialog 的底色，
    # 对话框客户区不再绘制 → Windows 露出未初始化的窗口表面，整窗全黑
    check("QWidget { color: %s; }" % theme.INK in qss,
          "QWidget 规则只设 color（不设 background，否则对话框会整窗变黑）")
    check("QMainWindow, QDialog { background: %s; }" % theme.WINDOW_BG in qss,
          "主窗口 / 对话框有明确底色")

    print("\n[M] 登录框 / 设置页的交互细节")
    from PyQt6.QtCore import Qt as _Q

    from clipsync_win import hotkey as hkmod
    from clipsync_win.config import Profile, Settings
    from clipsync_win.ui import HotkeyEdit, LoginDialog, SettingsDialog, normalize_server_url

    # 地址归一化：以前用 rstrip("/") 会把「https://」削成「https:」，
    # 存进配置后服务器列表里就显示成「https: — https:（未登录）」
    check(normalize_server_url("https://") == "https://", "只有协议头时保留输入")
    check(normalize_server_url("192.168.1.10:8787/") == "192.168.1.10:8787/",
          "缺协议不自动补全且保留输入")

    class _RegCtl:
        class settings:
            device_id = "test-device"

    lg = LoginDialog(None, Profile(), "登录 ClipSync", controller=_RegCtl)
    lg_btns = [b.text() for b in lg.findChildren(__import__(
        "PyQt6.QtWidgets", fromlist=["QPushButton"]).QPushButton)]
    check("注册新账号" in lg_btns, "登录框有「注册新账号」入口")
    check(lg.btn_register.isVisibleTo(lg), "登录流程里注册入口是可见的")
    check(not hasattr(lg, "ed_pass2"), "登录框本身没有「确认密码」（不和登录挤在一起）")
    lg.ed_user.setText("testuser")
    check(lg.ed_user.text() == "testuser", "登录输入框可编辑")
    original_width = lg.width()
    dynamic_label = __import__("PyQt6.QtWidgets", fromlist=["QLabel"]).QLabel("长文案" * 30)
    lg.layout().addWidget(dynamic_label)
    lg.fit_form_width()
    check(lg.width() >= original_width and lg.width() <= app.primaryScreen().availableGeometry().width() - 40
          and dynamic_label.wordWrap(), "登录框长文案自动换行且受屏幕约束")
    lg.close()

    lg2 = LoginDialog(None, Profile(), "新增服务器", config_mode=True)
    check(not lg2.btn_register.isVisibleTo(lg2), "没有控制器时不显示注册入口")
    check(lg2.btn_login.text() == "保存" and lg2.btn_immediate_login.text() == "登录并立即保存"
          and lg2.ed_pass.echoMode().name == "Password", "服务器配置模式提供登录并保护密码")
    check(any("取消设置不能撤销" in label.text() for label in lg2.findChildren(
        __import__("PyQt6.QtWidgets", fromlist=["QLabel"]).QLabel)), "配置模式说明保存后再登录")
    lg2.close()

    from clipsync_win.ui import USERNAME_RE, RegisterDialog, valid_server_url
    from unittest.mock import patch, Mock
    for address in ("example.test:8787", "https://", "https://example.test:99999", "https://[bad"):
        check(not valid_server_url(normalize_server_url(address)), f"无效地址被拒绝：{address}")
    check(valid_server_url("http://127.0.0.1:8787"), "显式 HTTP 地址保持原意")
    invalid_login = LoginDialog(None, Profile(), controller=_RegCtl)
    invalid_login.ed_user.setText("alice")
    with patch("clipsync_win.ui.dialog.error") as error, patch("clipsync_core.net.fetch_cert_fingerprints") as probe:
        for address in ("example.test:8787", "https://example.test:99999", "http://example.test"):
            invalid_login.ed_url.setText(address)
            invalid_login.accept()
            check(error.called and invalid_login.ed_url.text() == address, f"登录拒绝地址且保留输入：{address}")
            error.reset_mock()
        invalid_login.ed_url.setText("https://example.test:99999")
        invalid_login._probe()
        check(error.called and not probe.called, "错误端口探测前被拒绝且不联网")
    invalid_login.close()


    invalid_reg = RegisterDialog(None, Profile(), _RegCtl)
    invalid_reg.ed_url.setText("example.test:8787")
    with patch("clipsync_win.ui.dialog.error") as error:
        invalid_reg._submit()
        check(error.called and invalid_reg.ed_url.text() == "example.test:8787", "注册无协议不联网且保留输入")
    invalid_reg.close()

    rd = RegisterDialog(None, Profile(), _RegCtl,
                        {"url": "https://clip.example.com:8787", "username": "rex"})
    check(hasattr(rd, "ed_pass2") and rd.ed_pass2.echoMode().name == "Password",
          "注册是独立对话框：有自己的密码 / 确认密码")
    check(rd.ed_url.text() == "https://clip.example.com:8787", "注册框沿用登录框填的地址")
    check(0 < rd.width() <= app.primaryScreen().availableGeometry().width() - 40,
          "注册框宽度不超过屏幕")
    check(bool(USERNAME_RE.match("rex.lee_2026")) and not USERNAME_RE.match("Rex"),
          "用户名规则与服务端一致（小写字母/数字/._-，3~32 位）")
    rd.show()
    app.processEvents()
    rd._busy(True)
    QTest.keyClick(rd, Qt.Key.Key_Escape)
    check(rd.isVisible() and rd._running, "注册进行中 Esc 不能关闭窗口")
    rd._busy(False)
    QTest.keyClick(rd, Qt.Key.Key_Escape)
    check(not rd.isVisible(), "注册结束后 Esc 可以关闭窗口")
    rd.ed_user.setText("testuser")
    check(rd.ed_user.text() == "testuser", "注册输入框可编辑")
    original_width = rd.width()
    dynamic_label = __import__("PyQt6.QtWidgets", fromlist=["QLabel"]).QLabel("长文案" * 30)
    rd.layout().addWidget(dynamic_label)
    rd.fit_form_width()
    check(rd.width() >= original_width and rd.width() <= app.primaryScreen().availableGeometry().width() - 40
          and dynamic_label.wordWrap(), "注册框长文案自动换行且受屏幕约束")
    rd.close()

    # 快捷键：点进去按键就能录入，而不是手打字符串
    from PyQt6.QtGui import QKeyEvent

    ed = HotkeyEdit("Ctrl+Alt+V")
    ed.keyPressEvent(QKeyEvent(QKeyEvent.Type.KeyPress, _Q.Key.Key_S,
                               _Q.KeyboardModifier.ControlModifier | _Q.KeyboardModifier.ShiftModifier))
    check(ed.value() == "Ctrl+Shift+S", f"快捷键可以按键录入（实际 {ed.value()}）")
    try:
        hkmod.parse_combo(ed.value())
        parsed = True
    except Exception:
        parsed = False
    check(parsed, "录入的组合键能被 parse_combo 解析（注册时不会失败）")
    ed.keyPressEvent(QKeyEvent(QKeyEvent.Type.KeyPress, _Q.Key.Key_Backspace,
                               _Q.KeyboardModifier.NoModifier))
    check(ed.value() == "", "Backspace 清空 = 关闭热键")

    class _Ctl:
        """够 SettingsDialog 用的最小控制器：未登录状态。"""
        client = None

        def __getattr__(self, name):
            return lambda *a, **k: None

    from types import SimpleNamespace
    for entry in ("_add", "_edit"):
        settings = Settings(profiles=[Profile(url="https://a.test", username="alice")])
        ctl = _Ctl()
        ctl.settings = settings
        sd_draft = SettingsDialog(None, settings, ctl)
        sd_draft.list_profiles.setCurrentRow(0)
        def fill_draft(dlg):
            check(dlg.config_mode and dlg.btn_login.text() == "保存" and hasattr(dlg, "ed_pass"),
                  f"设置{entry}使用配置模式")
            check(dlg.btn_register.isVisibleTo(dlg), f"设置{entry}保留注册入口")
            dlg.ed_url.setText("https://b.test")
            dlg.ed_user.setText("bob")
            dlg.accept()
            return dlg.result()
        with patch.object(LoginDialog, "exec", fill_draft):
            getattr(sd_draft, entry)()
        changed = sd_draft.settings.profiles[-1 if entry == "_add" else 0]
        check(changed.url == "https://b.test" and changed.username == "bob",
              f"设置{entry}只更新草稿")
        sd_draft.reject()
        check(len(settings.profiles) == 1 and settings.profiles[0].url == "https://a.test"
              and settings.profiles[0].username == "alice", f"设置{entry}取消不更改原配置")

    for outcome in ("cancel", "failure", "success", "snapshot"):
        ctl = SimpleNamespace(settings=SimpleNamespace(device_id="fake"), pool=SimpleNamespace(submit=Mock()),
                              _auth_generation=1)
        check_snapshot = Mock(side_effect=ValueError("草稿未保存") if outcome == "snapshot" else None,
                              return_value=b"snapshot")
        lg3 = LoginDialog(None, Profile(url="https://a.test", username="alice"), controller=ctl,
                          registration_check=check_snapshot, config_mode=True)
        lg3.ed_pass.setText("test-password")
        with patch("clipsync_win.ui.dialog.confirm", return_value=outcome != "cancel"), \
             patch("clipsync_win.ui.dialog.error") as error:
            lg3._login_now()
            if outcome in ("cancel", "snapshot"):
                check(not ctl.pool.submit.called and lg3.login_client is None,
                      f"登录{outcome}不提交任务")
            else:
                check(ctl.pool.submit.called and lg3._running, "登录在工作池执行")
                lg3.reject()
                check(lg3._running and lg3.result() == 0, "登录中拒绝关闭")
                callbacks = ctl.pool.submit.call_args.kwargs
                if outcome == "failure":
                    callbacks["on_error"]("认证失败")
                    check(error.called and lg3.login_client is None and not lg3._running, "认证失败不保存")
                else:
                    client = Mock()
                    with patch("clipsync_core.client.ClipSyncClient", return_value=client) as factory:
                        result = ctl.pool.submit.call_args.args[0]()
                    client.login.assert_called_once_with("alice", "test-password")
                    check(result is client and factory.call_args.args[0] == "https://a.test",
                          "工作线程按表单连接目标登录")
                    callbacks["on_done"](client)
                    check(lg3.login_client is client and lg3.login_snapshot == b"snapshot"
                          and "password" not in lg3.login_values and not lg3.ed_pass.text(),
                          "认证成功只传递会话，不传递明文密码")
        lg3.close()

    for mode in ("active", "inactive", "failure", "stale_generation"):
        settings = Settings(profiles=[Profile(url="https://a.test", username="alice"),
                                      Profile(url="https://b.test", username="bob")])
        ctl = _Ctl()
        ctl.settings = settings
        ctl._auth_generation = 2
        ctl.save_registered_profile = Mock(side_effect=OSError("保存失败") if mode == "failure" else None,
                                           return_value=0 if mode == "active" else 1)
        sd_login = SettingsDialog(None, settings, ctl)
        fake = SimpleNamespace(login_values={}, login_client=object(), login_snapshot=b"snapshot",
                               login_generation=1 if mode == "stale_generation" else 2)
        with patch("clipsync_win.ui.dialog.error") as error:
            sd_login._save_login_result(0 if mode == "active" else 1, fake)
            if mode in ("failure", "stale_generation"):
                check(error.called, f"登录{mode}不报告保存成功")
            else:
                check(ctl.save_registered_profile.call_args.kwargs["login"] and
                      ("当前服务器未切换" in sd_login.lbl_server.toPlainText()) == (mode == "inactive"),
                      f"登录{mode}显示正确连接状态")
            if mode == "stale_generation":
                check(not ctl.save_registered_profile.called, "过期登录不覆盖更新后的连接")
        sd_login.close()

    for entry in ("_add", "_edit"):
        for failed in (False, True):
            settings = Settings(profiles=[Profile(url="https://a.test", username="alice")])
            ctl = _Ctl()
            ctl.settings = settings
            ctl.registration_settings_snapshot = Mock(return_value=b"snapshot")
            ctl.save_registered_profile = Mock(side_effect=OSError("账号已注册，保存失败") if failed else None,
                                               return_value=0)
            sd_registration = SettingsDialog(None, settings, ctl)
            sd_registration.list_profiles.setCurrentRow(0)
            fake = SimpleNamespace(login_client=None, registered_client=object(), registered_values={"url": "https://b.test"},
                                   registration_snapshot=b"snapshot", exec=lambda: True)
            with patch("clipsync_win.ui.LoginDialog", return_value=fake) as factory, \
                 patch("clipsync_win.ui.dialog.error") as error:
                getattr(sd_registration, entry)()
                check(factory.call_args.args[3] is ctl and factory.call_args.kwargs["config_mode"]
                      and ctl.save_registered_profile.called, f"设置{entry}注册交给控制器处理")
                check(error.called == failed, f"设置{entry}本地保存失败正确报告")
            sd_registration.close()

    sd = SettingsDialog(None, Settings(), _Ctl())
    sd_btns = [b.text() for b in sd.findChildren(__import__(
        "PyQt6.QtWidgets", fromlist=["QPushButton"]).QPushButton)]
    check("关于 ClipSync" not in sd_btns, "设置页不再有「关于」入口（关于在帮助菜单里）")
    check(not sd.b_pwd.isEnabled() and not sd.b_dev.isEnabled() and not sd.b_logout.isEnabled(),
          "未登录时账号类按钮置灰（不再点进去弹登录框）")
    sd.ed_hotkey.setText("Ctrl+Shift+S")
    check(sd.ed_hotkey.text() == "Ctrl+Shift+S", "设置输入框可编辑")
    original_width = sd.width()
    dynamic_label = __import__("PyQt6.QtWidgets", fromlist=["QLabel"]).QLabel("长文案" * 30)
    sd.layout().addWidget(dynamic_label)
    sd.fit_form_width()
    check(sd.width() >= original_width and sd.width() <= app.primaryScreen().availableGeometry().width() - 40
          and dynamic_label.wordWrap(), "设置框长文案自动换行且受屏幕约束")
    sd.close()

    from PyQt6.QtCore import QRect
    from PyQt6.QtWidgets import QLabel
    from unittest.mock import patch
    class SmallScreen:
        def availableGeometry(self):
            return QRect(0, 0, 360, 300)
    for form in (LoginDialog(None, Profile(), controller=_RegCtl),
                 RegisterDialog(None, Profile(), _RegCtl)):
        extra = QLabel("长文案" * 120)
        form.layout().insertWidget(0, extra)
        with patch.object(form, "screen", return_value=SmallScreen()):
            form.fit_form_screen()
        form.show()
        app.processEvents()
        scroll = getattr(form, "_form_scroll", None)
        check(scroll is not None and form.width() <= 320 and form.height() <= 220
              and extra.wordWrap(), "小屏表单启用滚动且长文案换行")
        buttons = form.findChildren(__import__("PyQt6.QtWidgets", fromlist=["QDialogButtonBox"]).QDialogButtonBox)
        if scroll and buttons:
            scroll.ensureWidgetVisible(buttons[-1])
            app.processEvents()
            check(scroll.verticalScrollBar().value() > 0 and buttons[-1].isVisibleTo(form),
                  f"小屏表单可滚动到确认按钮（值 {scroll.verticalScrollBar().value()}，最大 {scroll.verticalScrollBar().maximum()}，可见 {buttons[-1].isVisibleTo(form)}）")
        else:
            check(False, "小屏表单可滚动到确认按钮")
        form.close()

    print("\n[N] 成功反馈优先状态栏 / 设置页排版")
    # 菜单栏不该有「退出」：关窗按钮 + 托盘右键才是退出入口
    menubar_cmds = [it.command for _t, items in menu.build(EMAIL) for it in items if it.command]
    check(menu.QUIT not in menubar_cmds, "主菜单栏里没有「退出」")
    check(menu.QUIT in [it.command for it in menu.tray(EMAIL) if it.command],
          "托盘菜单里保留「退出」")

    import clipsync_win.app as appmod2
    from unittest.mock import Mock, patch
    ctl = type("FlashStub", (), {})()
    ctl.window = win
    ctl.log = Mock()
    ctl.silent = False
    timers = []
    with patch.object(appmod2.toast, "show") as show_toast, \
         patch.object(appmod2.QTimer, "singleShot", side_effect=lambda ms, fn: timers.append(fn)):
        for word in ("已上传", "已删除", "已复制到剪贴板", "已保存到"):
            win.set_phase("待命")
            appmod2.Controller.flash(ctl, word, level="ok")
            check(win.lbl_phase.text() == word and win.lbl_phase.property("role") != "error",
                  f"可见主窗口成功反馈「{word}」显示在状态栏")
            timers.pop()()
            check(win.lbl_phase.text() == "待命", "提示结束恢复原状态")
        check(not show_toast.called, "可见主窗口成功反馈不弹提示条")

    # 数字框：不要上下箭头、不要后缀，单位写在标签里
    check("QSpinBox::up-button" in qss and "width: 0" in qss, "数字框的上下箭头被 QSS 收成 0 宽")
    sd2 = SettingsDialog(None, Settings(), _Ctl())
    for name in ("sp_auto_max", "sp_debounce", "sp_ttl", "sp_history"):
        sp = getattr(sd2, name)
        check(sp.suffix() == "" and 64 <= sp.width() < sd2.FIELD_W
              and sp.fontMetrics().horizontalAdvance(str(sp.maximum())) + 20 <= sp.width(),
              f"{name}：数字框紧凑且能显示最大值")
    check(0 < sd2.width() <= app.primaryScreen().availableGeometry().width() - 40,
          "设置窗口宽度不超过屏幕")
    sd2.close()

    # 服务端版本：登录/测试连接时取到，服务器列表里显示
    check("server_version" in Profile.__dataclass_fields__, "Profile 记得住服务端版本")
    st3 = Settings()
    st3.profiles = [Profile(server_version="1.2.3", url="https://clip.example.com",
                            username="rex", name="测试服务器")]
    sd3 = SettingsDialog(None, st3, _Ctl())
    text = sd3.list_profiles.item(0).text()
    check("服务端 v1.2.3" in text, f"服务器列表显示服务端版本（{text}）")
    sd3.close()

    print("\n[O] 连接卡片（延迟）/ 预览遮罩 / 类型图标")
    from clipsync_core.framing import KIND_FILE, KIND_IMAGE, KIND_TEXT, Preview
    from clipsync_win.config import Settings
    from clipsync_win.ui import fmt_latency, mask_text, preview_cell, thumb_pixmap

    HIST_COLS = HistoryWindow.COLS

    # 延迟：真实数字 + 单位；超时/失败走语义色，不再显示一个假的固定值
    check(fmt_latency(23.4) == "23 ms", f"延迟格式化（{fmt_latency(23.4)}）")
    check(fmt_latency(0.4) == "<1 ms", "亚毫秒显示 <1 ms")
    check(fmt_latency(1500) == "1.5 s", "秒级延迟不显示成一长串毫秒")
    win.set_latency(23)
    check(win.lbl_latency.text() == "延迟 23 ms", f"卡片上显示真实延迟（{win.lbl_latency.text()}）")
    win.set_latency(None, pending=True)
    check("检测中" in win.lbl_latency.text() and not win.btn_latency.isEnabled(),
          "探测中禁用刷新按钮（不堆线程）")
    win.set_latency(None, error="超时")
    check(win.lbl_latency.text() == "延迟 超时" and win.lbl_latency.property("role") == "warn",
          "探测失败标语义色")
    check(win.btn_latency.isEnabled(), "失败后刷新按钮恢复可用")

    # 文本预览遮罩：露开头、其余用 ●；短文本（验证码）只露 1 个字
    masked = mask_text("ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAI rex@studio")
    check(masked.startswith("ssh-ed") and "●" in masked and "AAAAI" not in masked,
          f"长文本只露开头几个字（{masked}）")
    check(mask_text("8848") == "8●●●", f"短文本只露 1 个字（{mask_text('8848')}）")
    check(mask_text("") == "", "空文本不报错")
    check(len(mask_text("x" * 400)) <= 6 + 18 + 1, "遮罩点有上限，不会把整行铺满")
    check(mask_text("第一行\n第二行").count("⏎") == 1, "换行显示成 ⏎，保持单行")

    # 预览单元格：文本走遮罩、图片带缩略图、没有缩略图要说清楚
    cap, tip, thumb = preview_cell(Preview(kind=KIND_TEXT, snippet="秘密内容 123456"),
                                   KIND_TEXT, True)
    check("●" in cap and "秘密内容 123456" != cap and thumb is None, "文本预览按遮罩渲染")
    cap2, _t2, _th2 = preview_cell(Preview(kind=KIND_TEXT, snippet="秘密内容 123456"),
                                   KIND_TEXT, False)
    check(cap2 == "秘密内容 123456", "关掉遮罩就显示全文")
    cap3, _t3, _th3 = preview_cell(Preview(kind=KIND_IMAGE, name="a.png", width=800, height=600),
                                   KIND_IMAGE, True)
    check(cap3.startswith("800×600") and "无缩略图" in cap3,
          f"图片预览显示尺寸并说明没有缩略图（{cap3}）")
    check(thumb_pixmap(Preview(kind=KIND_IMAGE, thumb_b64="not-base64")) is None,
          "坏缩略图不炸，退回文字说明")

    # 列表列：图标并进「类型」列，缩略图在「内容预览」列
    check(HIST_COLS[:3] == ["类型", "内容预览", "复制"] and len(HIST_COLS) == 6,
          f"列头是「类型 / 内容预览 / …」（{HIST_COLS}）")
    # 连接卡片底部是三个按钮，不是一个「账号 / 服务器…」菜单入口
    btns = [win.btn_account.text(), win.btn_switch.text(), win.btn_server.text()]
    check(btns == ["登录", "切换服务器", "服务器设置"], f"三个并排按钮（{btns}）")
    win.set_logged_in(True)
    check(win.btn_account.text() == "重新登录", "登录后第一个按钮变成「重新登录」")
    win.set_logged_in(False)
    check(win.btn_account.text() == "登录", "未登录时回到「登录」")
    check(hasattr(win, "_show_switch_menu") and not hasattr(win, "build_account_menu"),
          "「切换服务器」自己弹列表，不再有旧的账号菜单")

    # 标题栏三个对齐按钮：默认居中，点了要真的改所有列的对齐
    check(win._align_btn_left.isCheckable() and win._align_btn_center.isChecked(),
          "标题栏有左 / 中 / 右三个对齐按钮，默认选中「居中」")
    from clipsync_core.client import ItemMeta

    now_ts = int(time.time())
    rows = [ItemMeta("t1", 100, now_ts - 30, now_ts + 3600),
            ItemMeta("i1", 5000, now_ts - 60, now_ts + 60),
            ItemMeta("f1", 90000, now_ts - 10, now_ts + 86400)]
    pvs = {"t1": Preview(kind=KIND_TEXT, snippet="abc"),
           "i1": Preview(kind=KIND_IMAGE, name="a.png", width=10, height=10),
           "f1": Preview(kind=KIND_FILE, name="a.pdf")}
    win.set_rows(rows, pvs)
    from PyQt6.QtCore import QItemSelectionModel
    for row in (0, 2):
        win.table.selectionModel().select(win.table.model().index(row, 0),
            QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows)
    check(set(win.selected_ids()) == {"t1", "f1"}, "历史支持多选")
    win.set_content_align("left")
    check(set(win.selected_ids()) == {"t1", "f1"}, "重绘保留全部选中项")
    generation = win._selection_generation
    win.set_rows(rows, pvs)
    win._on_header_clicked(3)
    check(win._selection_generation == generation and set(win.selected_ids()) == {"t1", "f1"},
          "无变化刷新及排序不会改变选区代数")
    check(win.btn_batch_save.isEnabled() and not win.btn_save.isEnabled(), "多选只启用批量操作")
    check(win.table.cellWidget(0, 2) is not None, "每行提供复制按钮")
    win.table.clearSelection()
    win._sort_col = None
    win._render_rows()
    win.set_content_align("center")
    center_v = int(Qt.AlignmentFlag.AlignCenter.value)
    check(win.table.item(0, 1).textAlignment() == center_v,
          "默认居中：内容预览列是居中对齐")
    win.set_content_align("left")
    check(win.table.item(0, 1).textAlignment() == int(Qt.AlignmentFlag.AlignLeft.value)
          and win._align_btn_left.isChecked(), "点「靠左」后整列变左对齐")
    win.set_content_align("right")
    check(win.table.item(0, 3).textAlignment() == int(Qt.AlignmentFlag.AlignRight.value),
          "点「靠右」后数值列也右对齐")
    # 表头不跟着变：按钮只管下面的数据行
    check(bool(win.table.horizontalHeader().defaultAlignment()
               & Qt.AlignmentFlag.AlignHCenter),
          "表头固定居中，切到靠右也还是居中")
    win.set_content_align("center")

    # 点表头排序：升降序切换，预览列不参与
    win._sort_col = None
    win._on_header_clicked(3)
    check([i.id for i in win.items] == ["t1", "i1", "f1"], "按大小升序")
    win._on_header_clicked(3)
    check([i.id for i in win.items] == ["f1", "i1", "t1"], "再点一次变降序")
    win._on_header_clicked(0)
    check([i.id for i in win.items] == ["t1", "i1", "f1"], "按类型排（文本→图片→文件）")
    win._on_header_clicked(1)
    check(win._sort_col == 0, "点「内容预览」列不排序（双击内容查看全文）")
    win._sort_col = None
    win._render_rows()

    # 两个新设置项要能存下来，并且设置页有对应的控件
    check("mask_text_preview" in Settings.__dataclass_fields__
          and "latency_refresh_seconds" in Settings.__dataclass_fields__,
          "设置里有「文本遮罩」与「延迟刷新间隔」")
    check(Settings().mask_text_preview is True, "默认开启文本遮罩")
    check(Settings().latency_refresh_seconds == 60, "默认每 60 秒刷新一次延迟")
    sd4 = SettingsDialog(None, Settings(), _Ctl())
    check(sd4.sp_latency.value() == 60 and sd4.sp_latency.suffix() == "",
          "服务器页有「延迟刷新（秒）」数字框")
    check(sd4.cb_mask.isChecked(), "同步页有「隐藏文本内容」勾选，默认开")
    sd4.close()

    # 「测试连接」：结果从 1 行变 2 行时，列表与按钮不能跟着上下跳（整窗抖动）
    from clipsync_win.ui import human_size_short

    check(human_size_short(412 * 1024) == "412 KB" and human_size_short(256 * 1024 * 1024) == "256 MB",
          "配额体积去掉多余的 .0（412.0 KB → 412 KB）")
    sd5 = SettingsDialog(None, Settings(), _Ctl())
    sd5.show()
    app.processEvents()
    h_list, y_btn = sd5.list_profiles.height(), sd5.btn_test.y()
    sd5._set_test_result("服务端可达：ClipSync Server v0.1.0（协议 v1）｜延迟 9 ms｜"
                         "单条上限 8.0 MB｜默认有效期 86400 秒")
    app.processEvents()
    check(sd5.list_profiles.height() == h_list and sd5.btn_test.y() == y_btn,
          f"测试结果变两行时布局不跳（列表 {h_list}→{sd5.list_profiles.height()}）")
    check("服务端可达" in sd5.lbl_server.toolTip(),
          "结果超长时悬停能看全文（tooltip）")
    sd5.close()

    print("\n[P] 设置页小屏与长文本")
    layout_settings = Settings()
    layout_settings.profiles = [
        Profile(name="短", url="https://first.invalid", username="alice", server_version="1.2.3"),
        Profile(name="较长的服务器名称", url="https://second.invalid", username="bob"),
        Profile(name="末项", url="https://third.invalid"),
    ]
    layout_settings.active = 2
    layout_dialog = SettingsDialog(None, layout_settings, _Ctl())
    class NormalScreen:
        def availableGeometry(self):
            return QRect(0, 0, 1280, 720)
    normal_screen = patch.object(layout_dialog, "screen", return_value=NormalScreen())
    normal_screen.start()
    layout_dialog.fit_form_screen()
    layout_dialog.show()
    app.processEvents()
    dpr = layout_dialog.devicePixelRatioF()
    grab = layout_dialog.grab()
    check(abs(grab.height() - layout_dialog.height() * dpr) <= 1
          and layout_dialog.height() <= NormalScreen().availableGeometry().height() - 80,
          f"设置窗口受屏幕限制，DPR={dpr}，逻辑高度={layout_dialog.height()}，物理高度={grab.height()}")
    layout_dialog.tabs.setCurrentIndex(1)
    app.processEvents()
    sync_scroll = layout_dialog.tabs.widget(1)
    sync_controls = (layout_dialog.cb_auto, layout_dialog.cb_auto_text, layout_dialog.cb_auto_image,
                     layout_dialog.cb_auto_file, layout_dialog.sp_auto_max, layout_dialog.sp_debounce,
                     layout_dialog.cb_auto_sync, layout_dialog.sp_ttl, layout_dialog.cb_thumb,
                     layout_dialog.cb_mask, layout_dialog.sp_history)
    viewport = sync_scroll.viewport()
    from PyQt6.QtCore import QRect
    for control in sync_controls:
        rect = QRect(control.mapTo(viewport, control.rect().topLeft()), control.size())
        check(control.isVisibleTo(viewport) and viewport.rect().contains(rect)
              and control.height() >= control.sizeHint().height(),
              f"同步控件完整可见：{control.text() if hasattr(control, 'text') else control.objectName()}")
    check(sync_scroll.verticalScrollBar().maximum() == 0, "同步页无需垂直滚动")
    layout_dialog.list_profiles.grab()
    from PyQt6.QtCore import QRect
    from PyQt6.QtGui import QImage, QPainter
    from PyQt6.QtWidgets import QHBoxLayout, QStyle, QStyleOptionViewItem
    profile_list = layout_dialog.list_profiles
    delegate = profile_list.itemDelegate()
    index = profile_list.model().index(0, 0)
    for enabled in (True, False):
        for selected in (True, False):
            for focused in (True, False):
                option = QStyleOptionViewItem()
                option.initFrom(profile_list)
                option.widget = profile_list
                option.rect = QRect(0, 0, 500, 32)
                option.state = QStyle.StateFlag.State_None
                if enabled:
                    option.state |= QStyle.StateFlag.State_Enabled | QStyle.StateFlag.State_Active
                if selected:
                    option.state |= QStyle.StateFlag.State_Selected
                if focused:
                    option.state |= QStyle.StateFlag.State_HasFocus
                image = QImage(500, 32, QImage.Format.Format_ARGB32)
                image.fill(QColor(theme.SURFACE))
                painter = QPainter(image)
                delegate.paint(painter, option, index)
                painter.end()
                bg = image.pixelColor(490, 16)
                metrics = profile_list.fontMetrics()
                marker = metrics.horizontalAdvance("当前") + 8
                widths = delegate.column_widths(metrics, 500 - 16 - marker - 24)
                x = 8 + marker
                ink_counts = []
                for width in widths:
                    ink_counts.append(sum(1 for yy in range(4, 28) for xx in range(x, min(x + width, 500))
                                          if max(image.pixelColor(xx, yy).red(), image.pixelColor(xx, yy).green(),
                                                 image.pixelColor(xx, yy).blue()) < 100))
                    x += width + 12
                check((not selected or bg == QColor(theme.Theme.accent_soft))
                      and min(bg.red(), bg.green(), bg.blue()) > 150 and all(ink_counts),
                      f"服务器列真实绘制可读（启用={enabled} 选中={selected} 焦点={focused}，墨迹={ink_counts}）")
    fields = [layout_dialog.list_profiles.item(i).data(Qt.ItemDataRole.UserRole + 1)
              for i in range(3)]
    check(fields[0][1:] == ("短", "https://first.invalid", "（alice · 服务端 v1.2.3）")
          and fields[2][0] == "当前", "服务器列数据与当前标记正确")
    delegate = layout_dialog.list_profiles.itemDelegate()
    metrics = layout_dialog.list_profiles.fontMetrics()
    sample_urls = ("http://192.0.2.10:8001", "https://example.invalid")
    layout_settings.profiles = [Profile(name="服务器", url=url, username="rex") for url in sample_urls]
    layout_dialog.settings.profiles = list(layout_settings.profiles)
    layout_dialog._reload_profiles(0)
    available = 400
    widths = delegate.column_widths(metrics, available)
    check(all(metrics.elidedText(url, Qt.TextElideMode.ElideRight, widths[1]) == url
              for url in sample_urls), "常见服务器地址按实际字体测量，不提前省略")
    example = SettingsDialog(None, layout_settings, _Ctl())
    example.show()
    app.processEvents()
    example_metrics = example.list_profiles.fontMetrics()
    example_available = (example.list_profiles.viewport().width() - 16
                         - example_metrics.horizontalAdvance("当前") - 8 - 24)
    example_widths = example.list_profiles.itemDelegate().column_widths(example_metrics, example_available)
    check(all(example_metrics.elidedText(url, Qt.TextElideMode.ElideRight, example_widths[1]) == url
              for url in sample_urls), "实际设置窗口内示例地址完整显示")
    example.close()
    check(sum(delegate.column_widths(metrics, 80)) <= 80,
          "窄列表按共享列收缩并保持列对齐")
    layout_settings.profiles = [
        Profile(name="短", url="https://first.invalid", username="alice", server_version="1.2.3"),
        Profile(name="较长的服务器名称", url="https://second.invalid", username="bob"),
        Profile(name="末项", url="https://third.invalid"),
    ]
    layout_settings.active = 2
    layout_dialog.settings.profiles = list(layout_settings.profiles)
    layout_dialog.settings.active = 2
    layout_dialog._reload_profiles(2)
    layout_dialog.list_profiles.setFocus()
    QTest.keyClick(layout_dialog.list_profiles, Qt.Key.Key_Home)
    QTest.keyClick(layout_dialog.list_profiles, Qt.Key.Key_Down)
    check(layout_dialog._current_index() == 1, "服务器列表支持键盘选择")
    layout_dialog.list_profiles.setCurrentRow(0)
    layout_dialog._del()
    layout_dialog._confirm_delete()
    check(layout_dialog.settings.active == 1 and layout_dialog.settings.profiles[1].name == "末项"
          and layout_dialog.list_profiles.item(1).data(Qt.ItemDataRole.UserRole + 1)[0] == "当前",
          "删除当前项之前的服务器不会改变当前服务器")
    layout_dialog.tabs.setCurrentIndex(3)
    app.processEvents()
    buttons = (layout_dialog.b_pwd, layout_dialog.b_dev, layout_dialog.b_logout)
    check([b.text() for b in buttons] == ["修改密码", "登录设备 / 撤销", "退出登录"]
          and "未登录" in layout_dialog.lbl_account_state.text(),
          "账号按钮不带硬编码省略号，未登录时说明禁用原因")
    check(layout_dialog.tabs.widget(3).verticalScrollBar().maximum() == 0,
          "高级页无需滚动")
    # 需求：切换四个标签页时窗口高度不得变化（按四页里最高的一页一次写死）
    heights = []
    for index in range(layout_dialog.tabs.count()):
        layout_dialog.tabs.setCurrentIndex(index)
        app.processEvents()
        heights.append(layout_dialog.height())
        check(layout_dialog.tabs.widget(index).verticalScrollBar().maximum() == 0,
              f"第 {index + 1} 页无需滚动")
    check(len(set(heights)) == 1,
          f"切换标签页时设置窗口高度恒定（实测={heights}）")
    layout_dialog.controller.client = object()
    layout_dialog.tabs.setCurrentIndex(0)
    layout_dialog.tabs.setCurrentIndex(3)
    app.processEvents()
    check(all(b.isEnabled() for b in buttons), "登录后切回高级页启用账号按钮")
    vertical = layout_dialog.account_buttons_layout.direction() == QHBoxLayout.Direction.TopToBottom
    check(all(b.width() >= b.fontMetrics().horizontalAdvance(b.text()) + 30 for b in buttons)
          and all((a.geometry().bottom() < b.geometry().top() if vertical
                   else a.geometry().right() < b.geometry().left()) for a, b in zip(buttons, buttons[1:])),
          "账号按钮文字完整且间距可见")
    layout_dialog.close()
    normal_screen.stop()
    from PyQt6.QtWidgets import QDialogButtonBox, QHBoxLayout, QScrollArea
    measured = SettingsDialog(None, Settings(), _Ctl())
    original_width = measured.width()
    measured.tabs.setTabText(0, "服务器配置选项" * 10)
    measured.fit_form_screen()
    cap_width = app.primaryScreen().availableGeometry().width() - 40
    check(measured.width() >= original_width and measured.width() <= cap_width
          and (measured.width() > original_width or original_width == cap_width),
          "设置窗口根据页签内容测量宽度并受屏幕限制")
    measured.close()
    settings = Settings()
    settings.profiles = [Profile(name="长服务器" * 100, url="https://example.invalid/" + "x" * 1000)]
    pending = []
    class TestController(_Ctl):
        def test_profile(self, profile, callback):
            pending.append(callback)
    small = SettingsDialog(None, settings, TestController())
    check(small.width() <= min(760, app.primaryScreen().availableGeometry().width() - 40),
          "超长服务器文本不能无限撑宽设置窗口")
    small_screen = patch.object(small, "screen", return_value=SmallScreen())
    small_screen.start()
    small.fit_form_screen()
    small.show()
    app.processEvents()
    box = small.findChild(QDialogButtonBox)
    check(small.width() <= 320 and small.height() <= 220 and box.isVisibleTo(small)
          and box.parent() is small, "小屏设置按钮固定在各页滚动区外")
    check(all(isinstance(small.tabs.widget(i), QScrollArea) for i in range(small.tabs.count())),
          "每个设置页独立滚动")
    for i in (0, 2):
        small.tabs.setCurrentIndex(i)
        app.processEvents()
        scroll = small.tabs.widget(i)
        scroll.horizontalScrollBar().setValue(scroll.horizontalScrollBar().maximum())
        app.processEvents()
        buttons = scroll.widget().findChildren(__import__("PyQt6.QtWidgets", fromlist=["QPushButton"]).QPushButton)
        buttons = [button for button in buttons if button.isVisibleTo(scroll.widget())]
        rightmost = max(buttons, key=lambda b: b.mapTo(scroll.widget(), b.rect().topRight()).x())
        right_edge = rightmost.mapTo(scroll.viewport(), rightmost.rect().topRight()).x()
        check(right_edge < scroll.viewport().width(), f"小屏第 {i + 1} 页最右按钮可横向滚动到达")
    for i in range(small.tabs.count()):
        small.tabs.setCurrentIndex(i)
        app.processEvents()
        scroll = small.tabs.widget(i)
        scroll.verticalScrollBar().setValue(scroll.verticalScrollBar().maximum())
        app.processEvents()
        check(box.isVisibleTo(small) and box.geometry().bottom() < small.height(),
              f"小屏第 {i + 1} 页滚动后保存和取消始终可见")
    small.tabs.setCurrentIndex(1)
    app.processEvents()
    small_scroll = small.tabs.widget(1)
    small_scroll.ensureWidgetVisible(small.sp_history)
    app.processEvents()
    last_rect = QRect(small.sp_history.mapTo(small_scroll.viewport(), small.sp_history.rect().topLeft()),
                      small.sp_history.size())
    check(small_scroll.verticalScrollBar().maximum() > 0
          and small_scroll.viewport().rect().contains(last_rect),
          "小屏同步页可滚动到最后一项")
    small.tabs.setCurrentIndex(3)
    app.processEvents()
    check(small.account_buttons_layout.direction() == QHBoxLayout.Direction.TopToBottom
          and all(b.width() >= b.fontMetrics().horizontalAdvance(b.text()) + 30
                  for b in (small.b_pwd, small.b_dev, small.b_logout)),
          "小屏账号按钮纵向排列且文字区完整")
    small.tabs.setCurrentIndex(0)
    small._test()
    long_result = "连接失败：" + "极长错误详情" * 500
    pending.pop()(long_result)
    app.processEvents()
    check(small.lbl_server.toPlainText() == long_result and small.lbl_server.verticalScrollBar().maximum() > 0
          and small.lbl_server.toolTip() == f"<p>{long_result}</p>", "超长连接结果完整保留并可滚动")
    item = small.list_profiles.item(0)
    check(item.toolTip() == f"<p>{item.text()}</p>" and small.list_profiles.textElideMode() == Qt.TextElideMode.ElideRight,
          "服务器长文本省略且提示保留全文")
    small._test()
    pending.pop()(None)
    check(small.btn_test.isEnabled() and small.lbl_server.toPlainText() == "测试已取消，请重新测试。",
          "控制器取消过期请求后恢复按钮且显示取消状态")
    small._test()
    small.list_profiles.clear()
    pending.pop()("过期结果")
    check(small.btn_test.isEnabled() and small.lbl_server.toPlainText() != "过期结果",
          "服务器删除后的过期回调恢复按钮且不覆盖结果")
    small.close()
    small_screen.stop()
    focus_dialog = SettingsDialog(None, settings, TestController())
    focus_dialog.show()
    app.processEvents()
    for activation in ("鼠标", "空格", "回车"):
        focus_dialog.sp_latency.lineEdit().deselect()
        focus_dialog.btn_test.setFocus()
        app.processEvents()
        count = len(pending)
        if activation == "鼠标":
            QTest.mouseClick(focus_dialog.btn_test, Qt.MouseButton.LeftButton)
        else:
            key = Qt.Key.Key_Space if activation == "空格" else Qt.Key.Key_Return
            QTest.keyClick(focus_dialog.btn_test, key)
        app.processEvents()
        check(len(pending) == count + 1 and not focus_dialog.btn_test.isEnabled()
              and not focus_dialog.sp_latency.hasFocus()
              and not focus_dialog.sp_latency.lineEdit().selectedText()
              and focus_dialog.list_profiles.hasFocus(),
              f"{activation}测试连接不使延迟秒数获得焦点或全选")
        QTest.mouseClick(focus_dialog.btn_test, Qt.MouseButton.LeftButton)
        check(len(pending) == count + 1, f"{activation}测试进行中不会重复提交")
        pending.pop()("测试完成")
        check(focus_dialog.btn_test.isEnabled(), f"{activation}测试结束后按钮恢复")
    focus_dialog.close()
    win.controller.settings.profiles = settings.profiles
    win.controller.settings.active = 0
    captured = []
    def capture_menu(menu, point):
        captured.append((menu.width(), menu.sizeHint().height(), point,
                         menu.actions()[0].toolTip(), win.frameGeometry()))
    with patch.object(Menu, "exec", capture_menu):
        win._show_switch_menu()
    width, height, point, tip, bounds = captured[0]
    check(width <= 420 and point.x() >= bounds.left() and point.x() + width - 1 <= bounds.right()
          and point.y() >= bounds.top() and point.y() + height - 1 <= bounds.bottom()
          and settings.profiles[0].url in tip, "长服务器切换菜单限宽、限定位置并保留完整提示")

    long_width = width
    win.controller.settings.profiles = [Profile(name="短", url="")]
    captured.clear()
    with patch.object(Menu, "exec", capture_menu):
        win._show_switch_menu()
    short_width, short_height, short_point, _, bounds = captured[0]
    check(short_width < long_width and short_point.x() >= bounds.left()
          and short_point.x() + short_width - 1 <= bounds.right()
          and short_point.y() + short_height - 1 <= bounds.bottom(),
          "短服务器菜单按内容收窄且保持窗口内")
    from PyQt6.QtCore import QPoint, QTimer
    from PyQt6.QtTest import QTest
    win.controller.settings.profiles = [Profile(name="第一台"), Profile(name="第二台")]
    win.controller.settings.active = 0
    switches = []
    def switch_profile(index):
        switches.append(index)
        win.controller.settings.active = index
        app.processEvents()
    def click_profile():
        menu = QApplication.activePopupWidget()
        action = menu.actions()[1]
        rect = menu.actionGeometry(action)
        QTest.mouseClick(menu, Qt.MouseButton.LeftButton, pos=QPoint(min(80, menu.width() - 2), rect.center().y()))
    with patch.object(win.controller, "switch_profile", side_effect=switch_profile, create=True):
        QTimer.singleShot(0, click_profile)
        win._show_switch_menu()
    check(switches == [1] and win.controller.settings.active == 1,
          "真实菜单点击切换只执行一次并更新当前服务器")
    win.controller.settings.profiles = [Profile(name=f"服务器 {i}", url=f"https://test.invalid/{i}")
                                        for i in range(100)]
    pages = []
    def capture_pages(menu, point):
        pages.append((menu.sizeHint().height(), point, [a.text() for a in menu.actions()]))
        return next((a for a in menu.actions() if a.text() == "下一页"), None)
    with patch.object(Menu, "exec", capture_pages):
        win._show_switch_menu()
    bounds = win.frameGeometry().intersected(win.screen().availableGeometry())
    check(len(pages) > 1 and all(point.y() >= bounds.top() and point.y() + height - 1 <= bounds.bottom()
                                 for height, point, _ in pages)
          and any(label.startswith("服务器 99　") for label in pages[-1][2]),
          "百个服务器分页后每页位于主窗口内且末项可达")

    print("\n" + "=" * 60)
    print(f"通过 {len(PASS)} 项，失败 {len(FAIL)} 项")
    for f in FAIL:
        print(f"  × {f}")
    return 1 if FAIL else 0


if __name__ == "__main__":
    import shutil
    import traceback

    code = 1
    try:
        from unittest.mock import Mock, patch
        with patch("clipsync_win.registry.is_autostart_enabled", return_value=False), \
             patch("clipsync_win.registry.sync_autostart", return_value="off"), \
             patch("PyQt6.QtGui.QGuiApplication.clipboard", return_value=Mock()):
            code = main()
    except BaseException:
        traceback.print_exc()
        code = 1
    finally:
        shutil.rmtree(_TMP, ignore_errors=True)
    sys.exit(code)
