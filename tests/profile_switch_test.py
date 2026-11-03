"""服务器配置「改了不生效」的回归测试。

    .venv/Scripts/python.exe tests/profile_switch_test.py

用户报的现象：在设置里「编辑服务器」改完地址保存后，连接卡片和历史列表
一直是旧服务器的内容，必须手动点「切换到此服务器」再登录一次才变。
根因是内存里的 client 还连着旧地址、卡片只在刷新回调里写。

这里用进程内服务端 + TestClient（不出网、不依赖真实 TLS）跑一遍：
登录 → 上传一条 → 改地址 → 保存（apply_settings）→ 期望自动重连、卡片换新；
再切到第二套配置，卡片同样立刻跟着走；「测试连接」的文案要带真实延迟。
"""

from __future__ import annotations

import os
import sys
import tempfile
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_TMP = tempfile.mkdtemp(prefix="clipsync-profile-")
_SRV = tempfile.mkdtemp(prefix="clipsync-profile-srv-")
os.environ["CLIPSYNC_CONFIG_DIR"] = os.path.join(_TMP, "config")
os.environ["CLIPSYNC_DATA_DIR"] = os.path.join(_TMP, "data")

sys.path.insert(0, os.path.join(ROOT, "client"))
sys.path.insert(0, os.path.join(ROOT, "client", "windows"))
sys.path.insert(0, os.path.join(ROOT, "tests"))
from _paths import require_server  # noqa: E402

sys.path.insert(0, require_server())

from fastapi.testclient import TestClient  # noqa: E402
from PyQt6.QtCore import QEvent, QSize  # noqa: E402
from PyQt6.QtGui import QPixmap  # noqa: E402
from PyQt6.QtWidgets import QApplication  # noqa: E402

from clipsync.api import App  # noqa: E402
from clipsync.config import Config  # noqa: E402
from clipsync.db import init_db  # noqa: E402

from clipsync_core import framing  # noqa: E402
from clipsync_core.client import ClipSyncClient  # noqa: E402
from clipsync_win import app as appmod  # noqa: E402
from clipsync_win import theme  # noqa: E402
from clipsync_win.config import Profile  # noqa: E402
from _fake_registry import install as install_fake_registry  # noqa: E402

install_fake_registry()

PASS, FAIL = [], []


def check(cond, msg):
    (PASS if cond else FAIL).append(msg)
    print(("  [OK]   " if cond else "  [FAIL] ") + msg)


def make_server(tmp):
    cfg = Config({
        "data_dir": tmp,
        "limits": {
            "max_item_bytes": 2 * 1024 * 1024,
            "max_preview_bytes": 64 * 1024,
            "max_total_bytes_per_user": 8 * 1024 * 1024,
            "max_items_per_user": 50,
            "default_ttl_seconds": 3600,
            "min_ttl_seconds": 60,
            "max_ttl_seconds": 7 * 86400,
            "list_page_size": 20,
            "list_max_page_size": 200,
        },
        "server_secret": "test-secret",
        "kdf_default_iterations": 120_000,     # 测试用，降低迭代次数
        "kdf_min_iterations": 100_000,
    }, "")
    cfg._derive_paths()
    os.makedirs(cfg["storage_dir"], exist_ok=True)
    init_db(cfg["db_path"])
    return App(cfg)


def wait(app, cond, timeout: float = 10.0) -> bool:
    """等后台线程把结果送回来（QThread 的信号要在事件循环里才派发）。"""
    end = time.time() + timeout
    while time.time() < end:
        app.processEvents()
        if cond():
            app.processEvents()
            return True
        time.sleep(0.02)
    return bool(cond())


def main():
    server = make_server(_SRV)
    http = TestClient(server.app, base_url="https://clip.local")
    real_client = ClipSyncClient

    def patched(url, **kw):
        c = real_client(url, **kw)
        c.session = http          # 请求直接打到进程内服务端
        return c

    appmod.ClipSyncClient = patched

    app = QApplication([])
    theme.Theme.build(appmod._app_icon())
    app.setStyleSheet(theme.Theme.stylesheet())
    ctrl = appmod.Controller(app)
    ctrl.settings.profiles[0].url = "https://clip.local"
    ctrl.settings.profiles[0].username = "alice"
    ctrl.apply_settings()

    print("\n[1] 登录与卡片")
    ctrl._run_auth(lambda c: c.register("alice", "Correct-Horse-Battery-42"))
    check(wait(app, lambda: ctrl.client is not None), "注册并登录成功")
    check(ctrl.window.lbl_server.text() == "https://clip.local",
          f"卡片显示当前服务器（{ctrl.window.lbl_server.text()}）")
    check(wait(app, lambda: "ms" in ctrl.window.lbl_latency.text()),
          f"卡片显示真实延迟（{ctrl.window.lbl_latency.text()}）")
    check(ctrl.window.btn_latency.isEnabled(), "延迟刷新按钮可点")

    ctrl._upload_captured(appmod.cb.Captured(framing.KIND_TEXT, "旧服务器的内容".encode()))
    check(wait(app, lambda: len(ctrl.window.items) == 1), "上传一条内容后列表有 1 条")

    print("\n[1.5] 单击「内容预览」看全文（双击才是复制）")
    ctrl.window.show()
    app.processEvents()
    ctrl.window._on_cell_clicked(0, 1)
    check(wait(app, lambda: not ctrl.window.overlay.isHidden(), timeout=8),
          "单击预览列弹出浮层")
    check(wait(app, lambda: "旧服务器的内容" in ctrl.window.overlay._txt.toPlainText(),
               timeout=8), "浮层里是完整正文（列表里是遮罩过的）")
    ctrl.window.overlay.mousePressEvent(type("E", (), {})())
    check(ctrl.window.overlay.isHidden(), "点图片以外的地方关闭浮层")

    # 图片浮层：小图不放大（放大会糊）、点图片本身不关、点卡片白边才关
    ov = ctrl.window.overlay
    pm = QPixmap(120, 80)
    pm.fill()
    ov.show_image(pm)
    app.processEvents()
    check(ov._img.size() == QSize(120, 80),
          f"小图按原始尺寸显示、不放大（{ov._img.width()}×{ov._img.height()}）")
    press = type("E", (), {"type": lambda self: QEvent.Type.MouseButtonPress})()
    ov.eventFilter(ov._img, press)
    check(not ov.isHidden(), "点图片本身不关闭浮层（要对着细节看）")
    ov.eventFilter(ov._card, press)
    check(ov.isHidden(), "点卡片白边关闭浮层")

    # 短正文别撑成半屏：卡片高度要贴着内容
    ov.show_text("短正文")
    app.processEvents()
    check(ov.height() > 300 and ov._card.height() < ov.height() * 0.45,
          f"短正文的卡片贴着内容（卡片 {ov._card.height()}px / 浮层 {ov.height()}px）")
    ov.close_overlay()

    print("\n[2] 测试连接要带真实延迟")
    got = {}
    ctrl.test_profile(ctrl.profile(), lambda text: got.setdefault("text", text))
    check(wait(app, lambda: "text" in got), "测试连接返回结果")
    text = got.get("text", "")
    check("服务端可达" in text and "延迟 " in text and "ms" in text,
          f"文案里有延迟数字：{text}")

    print("\n[3] 改地址后不向新服务器发送旧令牌")
    ctrl.settings.profiles[0].url = "https://clip.new"
    ctrl.apply_settings()
    app.processEvents()
    check(ctrl.client is None, "新地址未使用旧令牌自动登录")
    check(ctrl.creds.get("https://clip.local|alice") is not None, "旧服务器凭据仍保留")
    check(ctrl.window.lbl_server.text() == "https://clip.new",
          f"卡片立刻显示新地址（{ctrl.window.lbl_server.text()}）")

    print("\n[4] 切换服务器")
    ctrl.settings.profiles.append(Profile(name="备用", url="https://clip.alt", username="alice"))
    ctrl.switch_profile(1, interactive=False)
    check(ctrl.settings.active == 1, "已切到第 2 套配置")
    check(ctrl.window.lbl_server.text() == "https://clip.alt",
          f"卡片跟着切到新服务器（{ctrl.window.lbl_server.text()}）")
    check(ctrl.client is None, "新服务器没有保存的令牌 → 不会假连接（等用户登录）")

    print("\n[5] 设置草稿、删除确认及过期连接测试")
    from unittest import mock
    from clipsync_win.ui import SettingsDialog
    from clipsync_win import registry
    ctrl.save_settings()
    before = open(ctrl.settings_path, 'rb').read()
    original = list(ctrl.settings.profiles)
    dlg = SettingsDialog(ctrl.window, ctrl.settings, ctrl)
    dlg.list_profiles.setCurrentRow(0)
    dlg._del()
    check(len(dlg.settings.profiles) == 2 and dlg._delete_target is dlg.settings.profiles[0],
          "删除先请求确认，不修改草稿")
    dlg._confirm_delete()
    check(len(dlg.settings.profiles) == 1 and ctrl.settings.profiles == original,
          "确认删除只修改草稿")
    dlg._use()
    dlg.reject()
    check(ctrl.settings.profiles == original and open(ctrl.settings_path, 'rb').read() == before,
          "取消设置不改变运行配置和磁盘")

    dlg = SettingsDialog(ctrl.window, ctrl.settings, ctrl)
    dlg.list_profiles.setCurrentRow(0)
    pending = []
    with mock.patch.object(ctrl, 'test_profile', side_effect=lambda p, cb: pending.append(cb)):
        dlg._test()
        dlg.list_profiles.setCurrentRow(1)
        pending[0]('旧测试结果')
        check(not dlg.lbl_server.toPlainText() and dlg.btn_test.isEnabled(),
              "切换选择后清除提示且忽略过期测试结果")
    dlg._del()
    check('保存后将切换' in dlg._delete_label.text(), "删除当前服务器明确提示保存后的处理")
    dlg._confirm_delete()
    with mock.patch.object(registry, 'sync_autostart', return_value='off'), \
         mock.patch.object(ctrl, '_rebind_client') as rebind, \
         mock.patch.object(ctrl, 'apply_settings'), \
         mock.patch.object(ctrl, 'change_storage_root', return_value=False):
        dlg.accept()
        check(rebind.call_count == 1 and ctrl.settings.active == 0 and len(ctrl.settings.profiles) == 1,
              "删除活动服务器保存后重新绑定")

    print("\n[6] 保存失败、版本竞态与连接中切换")
    from clipsync_win.config import Settings
    with mock.patch.object(registry, 'is_autostart_enabled', return_value=False), \
         mock.patch.object(ctrl, 'change_storage_root', return_value=False):
        dlg = SettingsDialog(ctrl.window, ctrl.settings, ctrl)
        dlg.settings.profiles.append(Profile(name='草稿', url='https://draft.test'))
        before_settings = __import__('copy').deepcopy(ctrl.settings)
        before_disk = open(ctrl.settings_path, 'rb').read()
        with mock.patch.object(Settings, 'save', side_effect=OSError('磁盘失败')), \
             mock.patch('clipsync_win.ui.dialog.error') as error, \
             mock.patch.object(ctrl, 'apply_settings') as apply:
            dlg.accept()
            check(error.called and not apply.called and ctrl.settings == before_settings
                  and open(ctrl.settings_path, 'rb').read() == before_disk,
                  '保存失败不提交草稿、磁盘及运行态')
        dlg.reject()

        dlg = SettingsDialog(ctrl.window, ctrl.settings, ctrl)
        ctrl.settings.current().server_version = '后台新版本'
        with mock.patch.object(ctrl, '_rebind_client') as rebind, mock.patch.object(ctrl, 'apply_settings'):
            dlg.accept()
            check(ctrl.settings.current().server_version == '后台新版本' and not rebind.called,
                  '后台版本更新被保留且不会触发重连')

        dlg = SettingsDialog(ctrl.window, ctrl.settings, ctrl)
        ctrl.settings.profiles.append(Profile(name='外部新增', url='https://external.test'))
        ctrl.save_settings()
        external_disk = open(ctrl.settings_path, 'rb').read()
        with mock.patch('clipsync_win.ui.dialog.error') as error, mock.patch.object(ctrl, 'apply_settings') as apply:
            dlg.accept()
            check(error.called and not apply.called and len(ctrl.settings.profiles) == 2
                  and open(ctrl.settings_path, 'rb').read() == external_disk,
                  '外部服务器配置变化时拒绝覆盖')
        dlg.reject()
        ctrl.settings.profiles.pop()
        ctrl.settings.profiles.append(Profile(name='切换目标', url='https://other.test'))
        ctrl.save_settings()
        ctrl.client = None
        generation = ctrl._auth_generation
        dlg = SettingsDialog(ctrl.window, ctrl.settings, ctrl)
        dlg.list_profiles.setCurrentRow(1)
        dlg._use()
        with mock.patch.object(ctrl, 'apply_settings'):
            dlg.accept()
        check(ctrl._auth_generation > generation and ctrl.settings.active == 1 and ctrl.client is None,
              '无客户端或重连期间切换使旧认证结果失效')

    with mock.patch.object(registry, '_IS_WIN', True), \
         mock.patch.object(registry, 'is_autostart_enabled', return_value=True), \
         mock.patch.object(registry, 'set_autostart', return_value=False):
        check(registry.sync_autostart(False) == 'failed', '关闭开机启动失败不伪报成功')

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
        code = main()
    except BaseException:
        traceback.print_exc()
        code = 1
    finally:
        shutil.rmtree(_TMP, ignore_errors=True)
        shutil.rmtree(_SRV, ignore_errors=True)
    sys.exit(code)
