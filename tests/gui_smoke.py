"""Windows 客户端界面冒烟测试（offscreen 模式，不需要真实显示器）。

    .venv/Scripts/python.exe tests/gui_smoke.py
"""

from __future__ import annotations

import os
import sys
import tempfile
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# 测试绝不碰用户真实目录：配置与数据都指到临时目录
_TMP = tempfile.mkdtemp(prefix="clipsync-gui-")
os.environ["CLIPSYNC_CONFIG_DIR"] = os.path.join(_TMP, "config")
os.environ["CLIPSYNC_DATA_DIR"] = os.path.join(_TMP, "data")

sys.path.insert(0, os.path.join(ROOT, "client"))
sys.path.insert(0, os.path.join(ROOT, "client", "windows"))

from PyQt6.QtCore import QTimer  # noqa: E402
from PyQt6.QtWidgets import QApplication  # noqa: E402

from clipsync_core.client import ItemMeta  # noqa: E402
from clipsync_core.framing import KIND_IMAGE, KIND_TEXT, Preview  # noqa: E402
from clipsync_win.app import Controller  # noqa: E402
from clipsync_win.hotkey import parse_combo  # noqa: E402
from clipsync_win.ui import LoginDialog, SettingsDialog, human_remain, human_size  # noqa: E402
from _fake_registry import install as install_fake_registry  # noqa: E402

install_fake_registry()

PASS, FAIL = [], []


def check(cond, msg):
    (PASS if cond else FAIL).append(msg)
    print(("  [OK]   " if cond else "  [FAIL] ") + msg)


def main():
    app = QApplication(sys.argv)

    print("\n[A] 控制器与界面构建")
    ctrl = Controller(app)
    check(ctrl.window is not None, "主窗口构建成功")
    check(ctrl.tray is not None, "托盘图标构建成功")
    from unittest.mock import patch
    with patch.object(ctrl, "_is_background", return_value=False), \
         patch("clipsync_win.app.dialog.error") as error_dialog:
        ctrl._handle_error("网络断开", "刷新失败")
        check("刷新失败：网络断开" in ctrl.window.lbl_phase.text() and not error_dialog.called,
              "普通刷新失败只在主界面提示")
        owner = object()
        ctrl._handle_error("操作失败", "设置失败", parent=owner)
        check(error_dialog.call_args.args == (owner, "设置失败", "操作失败"),
              "设置对话框内的失败保留错误框")
        with patch.object(ctrl, "open_login") as login:
            ctrl._handle_error("401 invalid_session", "刷新失败")
            check(login.called and "请重新登录" in error_dialog.call_args.args[2],
                  "登录失效保留错误框和重新登录")

    with patch.object(ctrl, "_ensure", return_value=True), \
         patch.object(ctrl.window, "selected_id", return_value="item"), \
         patch.object(ctrl.window, "request_history_confirmation", side_effect=lambda callback, *args: callback()), \
         patch.object(ctrl.pool, "submit", side_effect=RuntimeError("提交失败")), \
         patch.object(ctrl, "_handle_error") as history_error:
        ctrl.client = object()
        ctrl.delete_selected()
        check(not ctrl._history_busy and history_error.call_args.args[1] == "删除失败",
              "删除提交同步失败后解除忙状态并报告错误")
        ctrl.clear_all()
        check(not ctrl._history_busy and history_error.call_args.args[1] == "清空失败",
              "清空提交同步失败后解除忙状态并报告错误")
        ctrl.client = None

    print("\n[B] 历史列表渲染（含加密预览解密后的展示）")
    now = int(time.time())
    items = [
        ItemMeta("id-text-0001", 123, now - 60, now + 3600),
        ItemMeta("id-image-0001", 45678, now - 120, now + 7200),
    ]
    previews = {
        "id-text-0001": Preview(kind=KIND_TEXT, name="", mime="text/plain", snippet="第一行\n第二行 秘密内容"),
        "id-image-0001": Preview(kind=KIND_IMAGE, name="shot.png", mime="image/png", snippet="",
                                 width=1920, height=1080),
    }
    ctrl.window.set_rows(items, previews)
    check(ctrl.window.table.rowCount() == 2, "表格渲染 2 行")
    check(ctrl.window.selected_id() is None, "未选中时返回 None")
    ctrl.window.table.selectRow(0)
    check(ctrl.window.selected_id() == "id-text-0001", "选中行可取出条目 ID")
    # 类型列：图标在类型文字前面（不再单独占一列空图标列）
    check(not ctrl.window.table.item(0, 0).icon().isNull(), "类型列前面有图标")
    # 文本预览默认遮罩：露开头几个字，其余用 ● 盖住（避免旁人一眼看光）
    preview = ctrl.window.table.item(0, 1).text()
    check(preview.startswith("第一行") and "秘密内容" not in preview and "●" in preview,
          f"文本摘要显示但已遮罩：{preview}")
    remain = ctrl.window.table.item(0, 4).text()
    check(remain.endswith("小时") or "分" in remain, "剩余有效期显示正常：" + remain)
    # 图片行：没有缩略图时明确说明（有缩略图时由 PreviewDelegate 直接画图）
    check("无缩略图" in ctrl.window.table.item(1, 1).text(),
          "没有缩略图的图片条目会说明原因：" + ctrl.window.table.item(1, 1).text())

    # 两条版本线要分得开：客户端 1.x、服务端 0.x，卡片上标明哪个是服务端并带协议号
    ctrl.window.set_server_version("0.1.0", 1)
    ver_text = ctrl.window.lbl_version.text()
    from clipsync_win.version import version_string

    check(ver_text == "服务端 v0.1.0 · 协议 v1", f"连接卡片标清服务端版本与协议（{ver_text}）")
    check(version_string().startswith("1."), f"客户端版本线是 1.x（{version_string()}）")
    check("服务端 v0." in ver_text, "服务端版本线是 0.x，与客户端区分开")

    print("\n[B2] 单击预览 / 双击复制")
    from clipsync_win.ui import PreviewDelegate

    check(isinstance(ctrl.window.table.itemDelegateForColumn(1), PreviewDelegate),
          "内容预览列由自绘 delegate 画缩略图")
    ctrl.fetch_selected = lambda: None          # 双击会去下载，这里只验分发
    ctrl.window._on_cell_clicked(0, 1)
    check(ctrl.window._preview_timer.isActive(), "单击「内容预览」列 → 准备弹预览")
    ctrl.window._on_double_click(None)
    check(not ctrl.window._preview_timer.isActive(), "双击取消预览（改去复制，不被打断）")
    ctrl.window._on_cell_clicked(0, 3)
    check(not ctrl.window._preview_timer.isActive(), "单击其它列只是选中，不弹预览")

    ov = ctrl.window.overlay
    ov.show_text("完整正文内容")
    # 主窗口没 show 时 isVisible() 恒为 False，用 isHidden() 判「有没有被藏起来」
    check(not ov.isHidden() and ov._txt.toPlainText() == "完整正文内容", "浮层显示全文")
    ov.mousePressEvent(type("E", (), {})())
    check(ov.isHidden(), "点浮层背景（图片以外）关闭")
    from PyQt6.QtGui import QPixmap as _QP

    pm = _QP(40, 20)
    pm.fill()
    ov.show_image(pm)
    check(not ov.isHidden() and not ov._img.pixmap().isNull() and ov._txt.isHidden(),
          "浮层显示图片（正文区收起）")
    ov.close_overlay()

    print("\n[B3] 预览仅在取回并完成布局后显示")
    from clipsync_core.framing import Payload

    class DelayedPool:
        def __init__(self):
            self.calls = []

        def submit(self, work, on_done=None, on_error=None):
            self.calls.append((work, on_done, on_error))

    class FakeClient:
        def download(self, item_id):
            return Payload(KIND_TEXT, "", "text/plain", item_id.encode("utf-8"))

    old_pool, old_client = ctrl.pool, ctrl.client
    pool, client = DelayedPool(), FakeClient()
    ctrl.pool, ctrl.client = pool, client
    ctrl.window.show()
    app.processEvents()
    ctrl.window.set_status("原状态")
    ctrl.window._preview_row = 0
    ctrl.window._open_preview()
    check(ov.isHidden() and ctrl.window.lbl_phase.text() == "正在取回预览…",
          "下载期间不显示中间弹窗，状态栏提示正在取回")
    first = pool.calls[-1]
    first[1](first[0]())
    check(not ov.isHidden() and ov._txt.toPlainText() == "id-text-0001"
          and ctrl.window.lbl_phase.text() == "原状态",
          "下载完成后显示正文并恢复原状态")
    ov.close_overlay()

    layouts = []
    original_layout = ov._layout_card
    def observe_layout():
        layouts.append(ov.isHidden())
        original_layout()
    ov._layout_card = observe_layout
    ov.show_text("首次显示时已布局")
    check(bool(layouts) and layouts[0], "浮层显示前先完成卡片布局")
    ov._layout_card = original_layout
    ov.close_overlay()

    ctrl.preview_item("old", KIND_TEXT)
    old = pool.calls[-1]
    ctrl.window._on_cell_clicked(0, 1)
    old[1](old[0]())
    check(ov.isHidden(), "再次点击后旧请求不能弹出预览")
    ctrl.window._preview_timer.stop()
    ctrl.window._open_preview()
    latest = pool.calls[-1]
    old[2]("旧请求失败")
    check(ov.isHidden() and ctrl.window.lbl_phase.text() == "正在取回预览…",
          "旧请求失败不会关闭新请求或清除其状态")
    latest[1](latest[0]())
    check(not ov.isHidden() and ov._txt.toPlainText() == "id-text-0001",
          "最新请求完成后才显示对应内容")
    ov.close_overlay()

    ctrl.preview_item("hidden", KIND_TEXT)
    hidden = pool.calls[-1]
    ctrl.window.hide()
    ctrl.window.show()
    hidden[1](hidden[0]())
    check(ov.isHidden() and ctrl.window.lbl_phase.text() == "原状态",
          "隐藏后重新显示窗口，旧预览不会弹出")
    ctrl.preview_item("double", KIND_TEXT)
    double = pool.calls[-1]
    ctrl.window._on_double_click(None)
    double[1](double[0]())
    check(ov.isHidden(), "双击复制会取消等待中的预览")

    ctrl.preview_item("cancel", KIND_TEXT)
    canceled = pool.calls[-1]
    ctrl.window._on_cell_clicked(0, 3)
    canceled[1](canceled[0]())
    check(ov.isHidden() and ctrl.window.lbl_phase.text() == "原状态",
          "点击其它列取消等待中的预览")
    notices = []
    old_flash = ctrl.flash
    ctrl.flash = lambda text, level="info": notices.append((text, level))
    ctrl.preview_item("bad", KIND_TEXT)
    pool.calls[-1][2]("网络错误")
    check(ov.isHidden() and ctrl.window.lbl_phase.text() == "原状态"
          and notices == [("预览失败：网络错误", "warn")],
          "下载失败不弹预览并报告错误")
    ctrl.flash = old_flash

    from PyQt6.QtCore import QByteArray, QBuffer, QIODevice
    image_data = QByteArray()
    buffer = QBuffer(image_data)
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    pm.save(buffer, "PNG")
    buffer.close()
    ctrl.preview_item("image", KIND_IMAGE)
    pool.calls[-1][1](Payload(KIND_IMAGE, "", "image/png", bytes(image_data)))
    check(not ov.isHidden() and not ov._img.pixmap().isNull() and ov._txt.isHidden(),
          "下载原图完成后直接显示图片")
    ov.close_overlay()
    ctrl.pool, ctrl.client = old_pool, old_client
    ctrl.window.hide()

    print("\n[C] 工具函数")
    check(human_size(2048) == "2.0 KB", f"体积格式化 {human_size(2048)}")
    check(human_remain(0) == "已过期", "过期显示")
    check(human_remain(90000).startswith("1天"), f"剩余时间 {human_remain(90000)}")
    mods, vk = parse_combo("Ctrl+Alt+V")
    check(mods == 0x0003 and vk == ord("V"), "热键解析 Ctrl+Alt+V")

    print("\n[D] 对话框构建")
    from PyQt6.QtWidgets import QLabel
    from clipsync_win.dialog import DialogBase

    for name in ("info", "warning", "question", "error", "lock"):
        icon_dlg = DialogBase()
        icon_dlg.build("标题", icon=name)
        label = next(label for label in icon_dlg.findChildren(QLabel) if label.pixmap() is not None)
        check(not label.pixmap().isNull() and label.width() > 0 and label.height() > 0,
              f"对话框 {name} 图标有效且有可见区域")
    for name in ("left", "center", "right"):
        button = getattr(ctrl.window, f"_align_btn_{name}")
        check(not button.icon().isNull() and button.iconSize().width() > 0
              and button.iconSize().height() > 0,
              f"列表对齐按钮 {name} 图标有效")
    dlg = LoginDialog(None, ctrl.settings.current())
    check(dlg.ed_url is not None and dlg.ed_pass.echoMode() == dlg.ed_pass.echoMode(), "登录框构建成功")
    dlg.ed_url.setText("https://192.168.1.10:8787")
    dlg.ed_user.setText("alice")
    dlg.ed_pass.setText("pw")
    v = dlg.values()
    check(v["url"] == "https://192.168.1.10:8787" and v["username"] == "alice", "登录框取值正确")

    sd = SettingsDialog(None, ctrl.settings, ctrl)
    check(sd.list_profiles.count() >= 1, "设置框服务器列表已加载")
    check(sd.cb_auto is not None and sd.sp_ttl is not None, "设置项构建成功")

    print("\n[D2] 启动与存储页")
    check(sd.tabs.count() == 4, f"设置共 4 个分页（实际 {sd.tabs.count()}）")
    check(sd.cb_autostart is not None, "有「开机自启动」勾选按钮")
    check(sd.cmb_start_mode.count() == 3, "启动形态三选一（静默/托盘/窗口）")
    check(sd.cmb_start_mode.currentData() in ("silent", "tray", "window"),
          f"启动形态当前值合法：{sd.cmb_start_mode.currentData()}")
    check(sd.cb_minimize.isChecked() is True, "默认关闭窗口时最小化到托盘")
    check(sd.ed_storage is not None, "数据目录可编辑")
    from clipsync_win import paths as _paths

    check(sd.ed_storage.placeholderText() == _paths.default_data_root(),
          f"数据目录占位显示默认路径：{sd.ed_storage.placeholderText()}")
    # 托盘菜单与菜单栏同源后不再有独立「开机自启动」项（那是漂移，规范 §五.2 单一来源）
    check(ctrl.tray_builder.actions.get("quit") is not None,
          "托盘菜单由 menu.build() 同源生成（含退出项）")
    # 规范 §五.6：托盘只放常用 3~5 项 + 分隔线 + 退出，不把整棵树搬过去
    tray_acts = [a for a in ctrl.tray_menu.actions() if not a.isSeparator()]
    check(not any(a.menu() is not None for a in ctrl.tray_menu.actions()),
          "托盘菜单是扁平列表（不再套五层子菜单）")
    check(len(tray_acts) <= 8, f"托盘条目数 {len(tray_acts)} ≤ 8（常用项 + 退出）")
    check(ctrl.tray_builder.actions.get("show-window") is not None,
          "托盘有「显示主窗口」")
    check(ctrl.tray_builder.actions.get("opt-auto-upload") is not None,
          "托盘的可勾选项与主菜单同 group（状态一处真值）")

    print("\n[E] 设置持久化往返")
    ctrl.settings.auto_upload = True
    ctrl.settings.default_ttl = 43200
    ctrl.settings.profiles[0].url = "https://example.invalid:8787"
    ctrl.settings.profiles[0].pins = ["aa" * 32]
    ctrl.save_settings()
    from clipsync_win.config import Settings

    reloaded = Settings.load(ctrl.settings_path)
    check(reloaded.auto_upload is True, "自动上传开关已持久化")
    check(reloaded.default_ttl == 43200, "默认有效期已持久化")
    check(reloaded.profiles[0].pins == ["aa" * 32], "证书指纹已持久化")

    print("\n[F] 剪贴板模块")
    from clipsync_win import clipboard as cbmod

    check(cbmod.capture() is None, "空剪贴板返回 None（offscreen 下无内容）")
    check(cbmod.make_thumbnail(b"not an image") is None, "非法图片数据返回 None")

    print("\n[H] 静默启动：不弹窗、不打断")
    silent_ctrl = Controller(app, silent=True)
    check(silent_ctrl.silent is True, "静默标志已生效")
    # 托盘不可用（offscreen 环境）时不能真「隐身」，否则用户会以为没启动
    check(silent_ctrl.minimized is silent_ctrl.tray_available,
          f"静默=不显示主窗口（托盘可用={silent_ctrl.tray_available}）")

    # 观察提示行为：规范 §七.5 静音清单 —— 不用托盘气泡（会响铃），
    # 改自绘右下角无焦点小窗（无声）
    silent_ctrl.tray_available = True
    shown = []
    silent_ctrl.tray.showMessage = lambda *a, **k: shown.append(a)
    silent_ctrl.notify("ClipSync", "普通提示")
    check(not shown, "不使用托盘气泡（系统通知会响铃）")
    silent_ctrl.notify("ClipSync", "错误提示", force=True)
    check(not shown, "连错误提示也不走系统通知")

    opened = []
    silent_ctrl.open_login = lambda **k: opened.append(1)
    silent_ctrl.client = None
    silent_ctrl.bootstrap()
    check(not opened, "静默启动且未登录时不弹登录框")
    check("未连接" in silent_ctrl.window.lbl_phase.text(), "状态栏如实提示未连接")

    silent_ctrl._handle_error("401 invalid_session")
    check(not opened, "静默模式下会话失效也不弹登录框")
    check(not shown, "会话失效也不走系统通知")

    print("\n[I] 存储目录切换与重启")
    check(hasattr(silent_ctrl, "change_storage_root"), "支持切换数据目录")
    check(hasattr(silent_ctrl, "restart_app"), "支持重启以生效")

    print("\n[G] 事件循环 200ms 无异常")
    QTimer.singleShot(200, app.quit)
    app.exec()
    check(True, "Qt 事件循环正常退出")

    print("\n" + "=" * 60)
    print(f"通过 {len(PASS)} 项，失败 {len(FAIL)} 项")
    for f in FAIL:
        print(f"  × {f}")
    return 1 if FAIL else 0


if __name__ == "__main__":
    import shutil

    code = 1
    try:
        code = main()
    finally:
        shutil.rmtree(_TMP, ignore_errors=True)
    sys.exit(code)
