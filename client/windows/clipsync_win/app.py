"""PC 客户端主控：托盘、剪贴板监听、上传/下载编排。"""

from __future__ import annotations

import argparse
import copy
import json
import logging
import ntpath
import re
import tempfile
import threading
from dataclasses import asdict
import os
import sys
import time
import traceback
from typing import Optional

import requests
from PyQt6.QtCore import QByteArray, QObject, QTimer, Qt
from PyQt6.QtGui import QPixmap
from PyQt6.QtWidgets import QApplication, QFileDialog, QSystemTrayIcon

from clipsync_core import crypto, framing
from clipsync_core.client import ApiError, ClipSyncClient
from clipsync_win import clipboard as cb
from clipsync_win import dialog, dwm, icons, logging_setup, paths, registry, theme, toast
from clipsync_win.about import AboutDialog
from clipsync_win.config import CredentialStore, Profile, Settings, dict_to_state, state_to_dict
from clipsync_win.hotkey import HotkeyManager
from clipsync_win.menu_builder import MenuBuilder
from clipsync_win.singleinstance import SingleInstanceGuard, wait_for_restart_parent
from clipsync_win.ui import (
    HistoryWindow, LoginDialog, SettingsDialog, fmt_latency, host_of, human_remain, human_size,
    human_size_short, make_icon,
)
from clipsync_win.version import (
    APP_DISPLAY_NAME, APP_MUTEX, APP_NAME, AUMID, EMAIL, MIN_WINDOWS_LABEL, PUBLISHER,
    version_quad, version_string,
)
from clipsync_win.workers import WorkerPool


def _suggested_save_name(payload):
    name = ntpath.basename((payload.name or "").replace("/", "\\"))
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).rstrip(". ")
    if name and not re.match(r"^(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\.|$)", name, re.I):
        return name
    if payload.kind == framing.KIND_TEXT:
        ext = ".txt"
    else:
        ext = {
            "image/jpeg": ".jpg", "image/png": ".png", "image/gif": ".gif",
            "image/webp": ".webp", "image/heic": ".heic", "image/heif": ".heif",
            "image/bmp": ".bmp", "image/tiff": ".tiff",
        }.get((payload.mime or "").split(";", 1)[0].strip().lower(), ".bin")
    return "clipboard" + ext


def _atomic_save_as(path: str, body: bytes, still_current=None):
    """写入同目录临时文件，成功后才替换目标；目标中途变化时拒绝覆盖。"""
    import stat

    path = os.path.abspath(path)
    directory = os.path.dirname(path)

    def identity():
        try:
            info = os.lstat(path)
        except FileNotFoundError:
            return None
        if not stat.S_ISREG(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
            raise OSError("目标不是普通文件，拒绝覆盖")
        return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)

    original = identity()
    fd, temporary = tempfile.mkstemp(prefix=".clipsync-save-", dir=directory)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(body)
            stream.flush()
            os.fsync(stream.fileno())
        if still_current is not None and not still_current():
            raise OSError("账号或选择已变化，保存已取消")
        if identity() != original:
            raise OSError("目标文件已变化，未覆盖，请重新选择")
        if original is None:
            # 避免从选择到写入之间出现的新文件被覆盖。
            if os.name == "nt":
                os.rename(temporary, path)
            else:
                os.link(temporary, path)
                os.unlink(temporary)
        else:
            os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


class CredentialSavedError(OSError):
    """认证凭据已保存，但后续配置或会话更新未完成。"""


class Controller(QObject):
    def __init__(self, app: QApplication, minimized: bool = False, silent: bool = False):
        super().__init__()
        self.app = app
        self._quitting = False
        # silent = 静默启动：不显示窗口、不弹任何模态框、不弹提示气泡
        self.silent = bool(silent)
        # 用户「请求」的后台启动方式（与窗口是否真的可见分开记：
        # 托盘不可用时窗口会被强制显示出来，但「别弹对话框」的意图要保留）
        self.requested_background = bool(minimized or silent)
        self.minimized = self.requested_background
        self.log = logging.getLogger("clipsync")

        # 配置在 exe 同目录的 config.json；凭据/日志/缓存在数据目录（用户可自定义，见 paths）
        self.settings_path = paths.settings_file()
        for line in paths.migrate_legacy(config_only=True):
            self.log.info("已迁移旧版数据 %s", line)
        existed = os.path.exists(self.settings_path)
        self.settings = Settings.load(self.settings_path)
        self.settings.apply_paths()
        if not existed:
            # 规范 §三.2 的前提：首次启动就落盘一份默认配置，
            # 否则「安装器检测到本地已有配置」永远不成立
            if not Settings.ensure_default(self.settings_path):
                self.log.warning("首次写入默认配置失败：%s", self.settings_path)
        self.vault_path = paths.vault_file()
        paths.ensure_layout()
        for line in paths.migrate_legacy():
            self.log.info("已迁移旧版数据 %s", line)

        self.creds = CredentialStore(self.vault_path)
        self.pool = WorkerPool()
        self.client: Optional[ClipSyncClient] = None
        self.guard: Optional[SingleInstanceGuard] = None
        self.last_sig = ""
        self.busy = False
        #: 建连时用的服务器参数指纹：设置里改过（编辑服务器）就与它不一致 → 自动重连
        self._client_sig = None
        self._auth_generation = 0
        #: 当前会话的凭据存在哪个 key 下（地址/账号改了要把令牌搬到新 key）
        self._client_creds_key = None
        self._latency_busy = False
        self._preview_request = 0
        self._preview_previous_status = None
        self._mask_state = bool(self.settings.mask_text_preview)
        #: 设置面板开着时全局热键被临时摘掉，apply_settings 不要抢着装回去
        self._hotkey_suspended = False
        self._sync_enabled = False
        self._sync_epoch = 0
        self._sync_token = None
        self._sync_identity = None
        self._sync_anchor = None
        self._sync_time = None
        self._sync_error = None
        self._sync_error_time = 0.0
        self._clipboard_revision = 0
        self._sync_capture_pending = None
        self.app.clipboard().dataChanged.connect(self._clipboard_changed)

        self.window = HistoryWindow(self)
        self.hidden = QWidget_Hidden()
        self.hotkeys = HotkeyManager()

        self.tray = QSystemTrayIcon(_app_icon(), self)
        self.tray.setToolTip("ClipSync")
        # 托盘菜单与主窗口菜单栏**同源**（规范 §五.2 单一来源）：
        # 同一份 menu.build() 数据、同一个 MenuBuilder、同一套分发器。
        # 不再手写第二套 —— 之前那套已经漂移（多出「开机自启动」、
        # 「自动上传」勾选两处各自维护）。
        self.tray_builder = MenuBuilder(self.window, self._tray_item)
        self.tray_menu = self.tray_builder.build_popup()
        self.tray.setContextMenu(self.tray_menu)
        self.tray.activated.connect(self._tray_activated)

        self.clip_timer = QTimer(self)
        self.clip_timer.setInterval(max(200, self.settings.auto_debounce_ms))
        self.clip_timer.timeout.connect(self.auto_tick)
        self.sync_timer = QTimer(self)
        self.sync_timer.setInterval(self.settings.auto_sync_interval_seconds * 1000)
        self.sync_timer.timeout.connect(self.auto_sync_tick)
        self.history_timer = QTimer(self)
        self.history_timer.setInterval(self.settings.history_sync_interval_seconds * 1000)
        self.history_timer.timeout.connect(self.auto_refresh_history)

        # 延迟自动刷新（间隔在设置 → 服务器页里配；0 = 只手动刷新）
        self.latency_timer = QTimer(self)
        self.latency_timer.timeout.connect(self.refresh_latency)

        # 勾选状态回填（窗口菜单栏 + 托盘菜单两处一起刷）
        self.window.sync_checks(self.settings.auto_upload, self.settings.thumbnails,
                                self.settings.minimize_to_tray)
        # 托盘不可用（极少数精简系统）时不能「隐身」，主窗口必须能正常显示
        self.tray_available = QSystemTrayIcon.isSystemTrayAvailable()
        if self.tray_available:
            self.tray.show()
        else:
            self.log.warning("系统托盘不可用，改为始终显示主窗口")
            self.window.set_status("系统托盘不可用，窗口关闭即退出")
            # 静默启动却无处落脚时，必须把窗口露出来，否则用户会以为没启动
            self.minimized = False

    # ------------------------------------------------------------------ 生命周期
    def _is_background(self) -> bool:
        """是否以「后台方式」启动：静默，或用户要求最小化启动。

        注意用 requested_background 而不是 self.minimized ——
        托盘不可用时窗口会被强制显示，但依然不该再弹登录框把人拦住。
        """
        return bool(self.silent or self.requested_background)

    def start(self):
        self._adopt_registry_autostart()
        self._restore_geometry()
        self.apply_settings()
        # 记下数据/配置目录，供卸载程序判断「数据是否被改到别处」（避免乱删）
        registry.write_env_notes(paths.data_root(), paths.config_dir())
        self.bootstrap()
        if not self.minimized:
            self.window.show()
        elif self.tray_available:
            self.log.info("以后台方式启动（托盘）")

    def _adopt_registry_autostart(self):
        """安装程序可能已经写好开机启动项，别在首次启动时又把它删掉。

        以注册表为准：注册表有、设置里没有 → 采纳为开启。
        """
        if not sys.platform.startswith("win"):
            return
        try:
            exists = registry.is_autostart_enabled()
        except Exception:
            return
        if exists and not self.settings.start_with_windows:
            self.settings.start_with_windows = True
            self.save_settings()
            self.log.info("检测到安装程序写入的开机启动项，已同步到设置")
        # 反过来（设置为开但注册表没有）交给 apply_settings 里的 sync_autostart 修复

    def quit(self):
        if self._quitting:
            return
        self._quitting = True
        self.hotkeys.uninstall(self.app)
        self._save_geometry()
        try:
            self.save_settings()
        except Exception as exc:
            self.log.exception("退出时保存设置失败")
            self.set_phase(f"退出时保存设置失败：{exc}", error=True)
        self.clip_timer.stop()
        self.sync_timer.stop()
        self.history_timer.stop()
        self.latency_timer.stop()
        if self.pool._live:
            self.set_phase("正在等待后台任务完成后退出…")
            self.tray.setToolTip("ClipSync：正在等待后台任务完成后退出")
        self.pool.shutdown(self._finish_quit)

    def _finish_quit(self):
        try:
            self.tray.hide()
        except Exception:
            pass
        try:
            # 只关本地套接字，互斥量由系统在进程结束时回收，避免退出时的竞争窗口。
            self.guard.shutdown()
        except Exception:
            pass
        self.app.quit()

    def _tray_activated(self, reason):
        # 左键单击 / 双击都唤起窗口，符合托盘程序的通行习惯
        if reason in (QSystemTrayIcon.ActivationReason.Trigger,
                      QSystemTrayIcon.ActivationReason.DoubleClick):
            self.show_window()

    def _tray_item(self, item):
        """托盘菜单分发器：与主窗口菜单栏共用同一套（规范 §五.5）。

        勾选项以托盘 builder 的当前状态取反后交给 on_menu_check，
        状态回填由 sync_checks 统一刷两处。
        """
        if item.group:
            on = self.tray_builder.is_checked(item.command)
            self.tray_builder.set_check(item.group, item.value, on)
            self.on_menu_check(item.group, on)
            return
        self.window.run_item(item)

    def show_window(self):
        self.window.show()
        self.window.setWindowState(self.window.windowState() & ~Qt.WindowState.WindowMinimized
                                   | Qt.WindowState.WindowActive)
        self.window.raise_()
        self.window.activateWindow()

    def notify(self, title: str, msg: str, force: bool = False, level: str = "info"):
        """程序内浮层提示（无声）。

        规范 §七.5 静音清单：不用托盘气泡 / 系统 Toast ——
        那个接口走系统通知，是否响铃由用户的「通知」设置决定，程序管不了。
        提示条是主窗口里的子控件（贴在中上方），不会盖住别的程序；
        level 三档：info 中性 / ok 完成 / warn 出错。
        """
        if self.silent and not force:
            self.log.info("提示（静默，不弹出）：%s / %s", title, msg)
            return
        text = f"{title}：{msg}" if title and msg else (title or msg)
        self.log.info("提示：%s", text.replace("\n", " "))
        toast.show(text, level=level, owner=self.window, force=force)

    def flash(self, text: str, level: str = "info"):
        """可见窗口的动作结果短暂显示在状态栏，后台使用提示条。"""
        if not text:
            return
        self.log.info("提示：%s", text.replace("\n", " "))
        if self.window.isVisible():
            label = self.window.lbl_phase
            if not getattr(self, "_flash_active", False) or label.text() != getattr(self, "_flash_text", None):
                self._flash_previous = (label.text(), label.property("role") == "error")
            self._flash_active = True
            self._flash_text = text
            self._flash_generation = getattr(self, "_flash_generation", 0) + 1
            generation = self._flash_generation
            self.window.set_phase(text, error=level == "warn")
            def restore():
                if generation != self._flash_generation:
                    return
                self._flash_active = False
                if label.text() == text:
                    previous, error = self._flash_previous
                    self.window.set_phase(previous, error=error)
            QTimer.singleShot(4000, restore)
        elif not self.silent:
            toast.show(text, level=level, owner=self.window, force=True)

    # ------------------------------------------------------------------ 窗口几何
    def _restore_geometry(self):
        raw = (self.settings.last_geometry or "").strip()
        if not raw:
            return
        try:
            ok = self.window.restoreGeometry(QByteArray.fromBase64(raw.encode("ascii")))
            if not ok or not _geometry_on_screen(self.window):
                self.window.resize(860, 560)
        except Exception:
            self.log.debug("窗口位置恢复失败，使用默认尺寸", exc_info=True)

    def _save_geometry(self):
        try:
            self.settings.last_geometry = bytes(self.window.saveGeometry().toBase64()).decode("ascii")
        except Exception:
            pass

    # ------------------------------------------------------------------ 客户端
    def profile(self) -> Profile:
        return self.settings.current()

    def build_client(self) -> ClipSyncClient:
        p = self.profile()
        self.log.info("连接服务器 %s（CA=%s，指纹锁定=%d 个）", p.url, p.cafile or "系统", len(p.pins))
        return ClipSyncClient(
            p.url,
            cafile=p.cafile or None,
            pins=list(p.pins),
            allow_insecure_http=p.allow_insecure_http,
            device_id=self.settings.device_id,
            use_system_proxy=p.use_system_proxy,
        )

    def _invalidate_auth_recovery(self):
        self._auth_generation += 1
        self._auth_recovery = None

    def bootstrap(self, _retry=0):
        """启动或手动刷新时恢复会话，同一周期最多尝试五次。"""
        if self._quitting or getattr(self, "_login_in_progress", False):
            return
        active = getattr(self, "_auth_recovery", None)
        if _retry:
            if active is None or active != self._auth_generation:
                return
            generation = active
        else:
            if active is not None and active == self._auth_generation:
                return
            self._auth_generation += 1
            generation = self._auth_generation
            self._auth_recovery = generation
        p = self.profile()
        if not p.url or not p.username:
            self._auth_recovery = None
            self._need_login("尚未配置服务器")
            return
        saved = self.creds.get(p.key())
        if not saved:
            self._auth_recovery = None
            self._need_login("本机没有保存的登录状态")
            return
        try:
            state = dict_to_state(saved)
        except Exception:
            self._auth_recovery = None
            self._need_login("本机登录状态已损坏")
            return
        if state.base_url != p.url or state.username != p.username:
            self._auth_recovery = None
            self._need_login("本机登录状态与服务器配置不一致")
            return

        self._latency_busy = False
        sig = self._profile_sig(p)
        try:
            c = self.build_client()
        except Exception:
            if self._auth_recovery == generation:
                self._auth_recovery = None
            raise

        def work():
            try:
                c.device_id = state.device_id
                c.server_info()
                c.resume(state)
                return c, None, False
            except ApiError as exc:
                cause = exc.__cause__
                transient = (exc.code == "network_error"
                             and isinstance(cause, (requests.exceptions.ConnectionError, requests.exceptions.Timeout))
                             and not isinstance(cause, (requests.exceptions.SSLError, requests.exceptions.ProxyError)))
                return None, str(exc), transient

        def done(result):
            if self._quitting or generation != self._auth_generation or sig != self._profile_sig(self.profile()):
                return
            client, err, transient = result
            if client is not None:
                self._auth_recovery = None
                try:
                    self._on_ready(client, resumed=True)
                except Exception as exc:
                    self._on_auth_error(exc)
                return
            delays = (5, 15, 30, 60)
            if transient and _retry < len(delays):
                delay = delays[_retry]
                self.window.set_status(f"连接失败：{err}，{delay} 秒后重试")
                self.log.warning("恢复会话网络失败，%s 秒后重试：%s", delay, err)

                def retry():
                    if not self._quitting and generation == self._auth_generation and sig == self._profile_sig(self.profile()):
                        self.bootstrap(_retry + 1)

                QTimer.singleShot(delay * 1000, retry)
            else:
                self._auth_recovery = None
                self._on_auth_error(err)

        def failed(error):
            if not self._quitting and generation == self._auth_generation and sig == self._profile_sig(self.profile()):
                self._auth_recovery = None
                self._on_auth_error(error)

        try:
            self.pool.submit(work, on_done=done, on_error=failed)
        except Exception:
            if self._auth_recovery == generation:
                self._auth_recovery = None
            raise

    def _need_login(self, why: str = ""):
        """需要人工登录时的统一入口。

        后台启动（--minimized / --silent）**一律不弹登录框**：
        开机自启时把用户从桌面拽出一个对话框是非常糟糕的体验。
        """
        tip = "右键托盘图标 → 账号 / 服务器 可登录"
        self.window.set_status(f"未连接：{why}。{tip}" if why else f"未连接：{tip}")
        if self._is_background():
            self.log.info("后台启动，跳过登录窗口（%s）", why or "未登录")
            return
        self.open_login(first=True)

    def _on_ready(self, client: ClipSyncClient, resumed: bool = False, persisted: bool = False):
        st = client.state
        if not persisted:
            self.creds.put(self.profile().key(), state_to_dict(st))
        try:
            self.client = client
            self._client_sig = self._profile_sig(self.profile())
            self._client_creds_key = self.profile().key()
            self.profile().username = st.username
            if not persisted:
                self.save_settings()
            self.window.set_connection(self.profile().url, f"{st.username}", "")
            self.window.set_logged_in(True)
            self.set_phase("就绪")
            if resumed:
                self.set_phase(f"已自动登录 {st.username}")
            if getattr(self, "_quitting", False):
                return
            self.fetch_server_version()
            self.refresh_latency()
            self.refresh()
        except Exception as exc:
            raise CredentialSavedError("登录凭据已保存，但后续配置或会话更新未完成。") from exc

    # ------------------------------------------------------------------ 延迟
    @staticmethod
    def _profile_sig(p: Profile) -> tuple:
        """连接参数指纹：任何一项变了都必须重建客户端（旧连接已不代表配置）。"""
        return (p.url, p.username, p.cafile, tuple(p.pins),
                bool(p.allow_insecure_http), bool(p.use_system_proxy))

    def refresh_latency(self, manual: bool = False):
        """测一次服务端往返延迟，结果落到连接卡片上。

        已登录就复用当前会话 —— 连接是热的，测出来的才是用户真实手感；
        没登录时另起一个临时客户端，只打不需要身份的最轻接口（/health）。
        只跑一个探测：上一次没回来之前再点，直接忽略。
        """
        p = copy.deepcopy(self.profile())
        device_id = self.settings.device_id
        if not p.url:
            self.window.set_latency(None)
            return
        if self._latency_busy:
            return
        self._latency_busy = True
        generation = self._auth_generation
        sig = self._profile_sig(p)
        self.window.set_latency(None, pending=True)
        reuse = self.client if (self.client is not None
                               and self._client_sig == self._profile_sig(p)) else None

        def work():
            c = reuse or ClipSyncClient(
                p.url,
                cafile=p.cafile or None,
                pins=list(p.pins),
                allow_insecure_http=p.allow_insecure_http,
                device_id=device_id,
                use_system_proxy=p.use_system_proxy,
                timeout=10.0,
            )
            return c.ping()

        def done(ms):
            if generation != self._auth_generation or sig != self._profile_sig(self.profile()):
                return
            self._latency_busy = False
            self.window.set_latency(ms)

        def failed(err):
            if generation != self._auth_generation or sig != self._profile_sig(self.profile()):
                return
            self._latency_busy = False
            msg = str(err)
            self.window.set_latency(None, error="超时" if "timeout" in msg.lower() else "失败")
            self.log.debug("延迟探测失败：%s", msg)
            if manual:
                self.flash(f"延迟探测失败：{msg}", level="warn")

        self.pool.submit(work, on_done=done, on_error=failed)

    def _sync_latency_timer(self):
        """按设置里的间隔启停定时探测（0 秒 = 只手动刷新）。"""
        sec = int(getattr(self.settings, "latency_refresh_seconds", 60) or 0)
        if sec <= 0 or not self.profile().url:
            self.latency_timer.stop()
            self.window.set_latency(None)
            return
        self.latency_timer.setInterval(max(5, sec) * 1000)
        if not self.latency_timer.isActive():
            self.latency_timer.start()
            self.refresh_latency()      # 刚开就测一次，别让用户干等一个周期

    def fetch_server_version(self):
        """登录成功后顺手取一次服务端版本（服务器列表与连接卡片都要显示）。"""
        client = self.client
        if client is None:
            return
        key = self.profile().key()
        generation = self._auth_generation

        def work():
            return client.server_info()

        def done(info):
            p = self.profile()
            if generation != self._auth_generation or client is not self.client or p.key() != key:
                return
            ver = (getattr(info, "version", "") or "").strip()
            if not ver:
                return
            p.server_version = ver
            self.save_settings()
            self.window.set_server_version(ver, int(getattr(info, "protocol", 0) or 0))

        self.pool.submit(work, on_done=done,
                         on_error=lambda e: self.log.debug("取服务端版本失败：%s", e))

    def _on_auth_error(self, err: str):
        self.client = None
        self._client_sig = None
        self.window.set_logged_in(False)
        self.window.set_status(f"连接失败：{err}")
        if self._is_background():
            # 后台启动不能弹登录框：用气泡告知（静默模式下也不弹，只记日志）
            self.log.warning("后台启动时登录失败：%s", err)
            self.notify("ClipSync 未登录", f"{err}\n右键托盘图标 → 账号 / 服务器",
                        level="warn")
            return
        self.open_login(first=True, error=str(err))

    def open_login(self, first: bool = False, error: str = ""):
        if getattr(self, "_login_in_progress", False):
            return
        self._invalidate_auth_recovery()
        self._login_in_progress = True
        try:
            p = self.profile()
            dlg = LoginDialog(self.window, p, "登录 ClipSync" + ("（需要重新登录）" if error else ""),
                              controller=self, registration_check=self.registration_settings_snapshot)
            if error:
                dlg.ed_url.setReadOnly(False)
            accepted = dlg.exec()
        finally:
            self._login_in_progress = False
        if not accepted:
            if first and self.client is None:
                self.window.set_status("未连接：可在托盘图标右键 → 账号 / 服务器 重新登录")
            return

        # 注册成功：RegisterDialog 已经把账号建好并登录了，直接接管，不用再登一次
        if dlg.registered_client is not None:
            try:
                self.save_registered_profile(self.settings.active, dlg.registered_values,
                                             dlg.registered_client, dlg.registration_snapshot)
            except Exception as exc:
                dialog.error(self.window, "账号已注册，本地保存未完成",
                             f"{exc}\n请勿重复注册，可使用原密码手动登录。")
                return
            self.flash("账号已注册并登录", level="ok")
            return

        v = dlg.values()
        old_identity = (p.url, p.username)
        self._apply_profile_values(p, v)
        if (p.url, p.username) != old_identity:
            self.last_sig = ""
            self._sync_capture_pending = None
        self.save_settings()
        self._run_auth(lambda c: c.login(v["username"], v["password"]))

    def _apply_profile_values(self, p, v: dict):
        """把登录 / 注册框的值写回当前配置（两处共用，免得漏字段）。"""
        old_url = p.url
        p.url, p.username = v["url"], v["username"]
        p.cafile, p.pins = v["cafile"], v["pins"]
        p.allow_insecure_http = v["allow_insecure_http"]
        p.use_system_proxy = bool(v.get("use_system_proxy", p.use_system_proxy))
        # 显式填写的名称优先；留空按地址命名。旧登录流程没有名称字段，保留其原行为。
        if "name" in v:
            p.name = v["name"].strip() or host_of(v["url"]) or "服务器"
        elif not p.name or (not old_url and p.name in ("默认服务器", "新服务器")):
            p.name = host_of(v["url"]) or "服务器"

    def registration_settings_snapshot(self):
        """注册前确认磁盘与共享的服务器列表完全一致。"""
        with open(self.settings_path, "rb") as f:
            raw = f.read()
        data = json.loads(raw)
        expected = [asdict(p) for p in self.settings.profiles]
        raw_profiles = data.get("profiles", [])
        if not isinstance(raw_profiles, list) or not all(isinstance(p, dict) for p in raw_profiles):
            raise ValueError("服务器配置格式无效，请先保存设置。")
        disk_profiles = [{**asdict(Profile()), **p} for p in raw_profiles] or [asdict(Profile())]
        if disk_profiles != expected or data.get("active", 0) != self.settings.active:
            raise ValueError("服务器设置有未保存的更改，请先保存设置再注册。")
        return raw

    def save_registered_profile(self, index: Optional[int], values: dict, client: ClipSyncClient, snapshot: bytes,
                                *, login=False):
        """立即保存认证结果；仅编辑活动配置时接管该会话。"""
        saved = [False]
        try:
            return Controller._save_registered_profile(self, index, values, client, snapshot, saved, login=login)
        except CredentialSavedError:
            raise
        except Exception as exc:
            if saved[0]:
                raise CredentialSavedError(f"登录凭据已保存，但后续操作未完成：{exc}") from exc
            raise

    def _save_registered_profile(self, index, values, client, snapshot, saved, *, login=False):
        action = "登录成功" if login else "账号已注册"
        st = client.state
        if (st is None or st.base_url != values["url"] or st.username != values["username"]
                or client.base_url != st.base_url
                or (client.cafile or "") != values["cafile"]
                or list(client.pins) != list(values["pins"])
                or bool(client.allow_insecure_http) != bool(values["allow_insecure_http"])
                or bool(client.session.trust_env) != bool(values.get("use_system_proxy", False))):
            raise ValueError(f"{action}，但返回的会话与目标服务器或账号不一致，未保存。")
        if index is not None and not 0 <= index < len(self.settings.profiles):
            raise ValueError(f"{action}，但目标服务器配置已不存在，未保存。")

        target = copy.deepcopy(self.settings.profiles[index]) if index is not None else Profile(name="新服务器")
        old_url = target.url
        self._apply_profile_values(target, values)
        if target.url != old_url:
            target.server_version = ""
        if any(p.key() == target.key() for i, p in enumerate(self.settings.profiles) if i != index):
            raise ValueError(f"{action}，但已有相同服务器和账号的配置，未保存。")

        try:
            if self.registration_settings_snapshot() != snapshot:
                raise ValueError("设置文件已发生变化")
        except Exception as exc:
            raise ValueError(f"{action}，但服务器配置发生变化，请保存设置后手动登录。") from exc
        try:
            self.creds.put(target.key(), state_to_dict(st))
            saved[0] = True
        except Exception as exc:
            raise OSError(f"{action}，但登录凭据保存失败，请稍后手动登录。") from exc
        data = json.loads(snapshot)
        if not data.get("profiles"):
            data["profiles"] = [asdict(Profile())]
        if index is None:
            data["profiles"].append(asdict(target))
            index = len(data["profiles"]) - 1
            active = False
        else:
            data["profiles"][index] = asdict(target)
            active = index == data.get("active", 0)
        temp_path = None
        try:
            fd, temp_path = tempfile.mkstemp(prefix=".clipsync-register-", dir=os.path.dirname(self.settings_path) or ".")
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
            if self.registration_settings_snapshot() != snapshot:
                raise ValueError("设置文件已发生变化")
            os.replace(temp_path, self.settings_path)
            temp_path = None
        except Exception as exc:
            raise CredentialSavedError(f"{action}，登录凭据已保存，但服务器配置未保存或已发生变化，请重新添加该服务器。") from exc
        finally:
            if temp_path is not None:
                try:
                    os.unlink(temp_path)
                except OSError:
                    pass

        if index == len(self.settings.profiles):
            self.settings.profiles.append(target)
        else:
            self.settings.profiles[index] = target
        if active:
            self._auth_generation += 1
            self._latency_busy = False
            self.last_sig = ""
            self.cancel_preview()
            self.window.overlay.close_overlay()
            self.window.set_rows([], {})
            self.window.set_latency(None)
            self.window.set_server_version(target.server_version, 0)
            try:
                self._on_ready(client, persisted=True)
            except Exception as exc:
                raise CredentialSavedError(f"{action}，凭据和配置已保存，但会话接管未完成。") from exc
        return index

    def revoke_temporary_client(self, client):
        if client is None or client.state is None:
            return

        def revoke():
            try:
                client.logout()
            except Exception as exc:
                self.log.warning("后台撤销临时会话失败：%s", exc)

        try:
            threading.Thread(target=revoke, daemon=True).start()
        except Exception as exc:
            self.log.warning("启动临时会话撤销失败：%s", exc)

    def _run_auth(self, fn):
        self.window.set_status("正在派生密钥并登录（PBKDF2 需要几秒）…")
        self.client = None
        self._client_sig = None
        self._auth_generation += 1
        generation = self._auth_generation
        self._latency_busy = False
        sig = self._profile_sig(self.profile())
        c = self.build_client()

        def work():
            try:
                fn(c)
            except Exception:
                self.revoke_temporary_client(c)
                raise
            return c

        def done(client):
            if getattr(self, "_quitting", False):
                if generation == self._auth_generation and sig == self._profile_sig(self.profile()):
                    try:
                        self.creds.put(self.profile().key(), state_to_dict(client.state))
                    except Exception:
                        self.log.exception("退出时保存登录凭据失败")
                        self.revoke_temporary_client(client)
                else:
                    self.revoke_temporary_client(client)
            elif generation == self._auth_generation and sig == self._profile_sig(self.profile()):
                try:
                    self._on_ready(client)
                except CredentialSavedError as exc:
                    self._on_auth_error(exc)
                except Exception as exc:
                    self.revoke_temporary_client(client)
                    self._on_auth_error(exc)
            else:
                self.revoke_temporary_client(client)

        self.pool.submit(work, on_done=done,
                         on_error=lambda e: self._on_auth_error(e) if generation == self._auth_generation and sig == self._profile_sig(self.profile()) and not getattr(self, "_quitting", False) else None,
                         finish_on_shutdown=True)

    def reconnect(self):
        self._auth_generation += 1
        self._latency_busy = False
        self.client = None
        self.open_login(first=True)

    def _rebind_client(self):
        """服务器配置被改过：拆掉旧连接，按新配置重连（不必手动再登录一次）。

        以前「编辑服务器」只改了 config.json，内存里的 client 还连着旧地址 ——
        连接卡片、历史列表永远停在旧服务器上，用户只能手动「切换到此服务器」
        再重新登录，看着就像改配置没生效。
        """
        p = self.profile()
        self._auth_generation += 1
        self.last_sig = ""
        self._client_creds_key = None
        self.client = None
        self._client_sig = None
        self._latency_busy = False
        self.cancel_preview()
        self.window.overlay.close_overlay()
        self.window.set_rows([], {})
        self.window.set_latency(None)
        self.window.set_connection(p.url or "未配置服务器",
                                   f"{p.username or '未登录'} · 未连接", "")
        self.window.set_server_version(p.server_version, 0)
        self.window.set_logged_in(False)

        # 不把旧服务器或旧账号的令牌发送到新的地址。
        saved = self.creds.get(p.key())
        if not saved:
            self.set_phase("服务器配置已更新，需要重新登录")
            self.flash("服务器配置已更新，请重新登录", level="warn")
            return
        try:
            state = dict_to_state(saved)
        except Exception:
            self.set_phase("服务器配置已更新，本机登录状态已损坏")
            return
        if state.base_url != p.url or state.username != p.username:
            self.set_phase("保存的登录状态与服务器配置不一致，请重新登录", error=True)
            return

        self.set_phase("服务器配置已更新，正在重连…")
        self.bootstrap()

    def switch_profile(self, index: int, interactive: bool = True):
        """切换到另一套服务器配置。

        有保存的令牌就直接恢复会话（不弹登录框）；没有且是用户主动切换时
        才走登录流程（interactive=False 用于设置页里点「切换到此服务器」，
        免得登录框弹在设置框背后）。
        """
        if not (0 <= index < len(self.settings.profiles)):
            return
        p = self.settings.profiles[index]
        if index == self.settings.active and self.client is not None:
            return
        self._auth_generation += 1
        self.last_sig = ""
        self.settings.active = index
        self.save_settings()
        self.client = None
        self._client_sig = None
        self._client_creds_key = None
        self._latency_busy = False
        self.cancel_preview()
        self.window.overlay.close_overlay()
        self.window.set_rows([], {})
        self.window.set_latency(None)
        self.window.set_connection(p.url or "未配置服务器", f"{p.username or '未登录'}", "")
        self.window.set_server_version(p.server_version, 0)
        self.window.set_logged_in(False)
        self.apply_settings()
        if self.creds.get(p.key()) or interactive:
            self.bootstrap()
        else:
            self.set_phase(f"已切换到「{p.name}」，还没有登录状态")

    def logout(self, parent=None):
        self._auth_generation += 1
        self._latency_busy = False
        self.last_sig = ""
        old_client = self.client
        self.creds.remove(self.profile().key())
        self.client = None
        self._client_sig = None
        self._client_creds_key = None
        p = self.profile()
        self.cancel_preview()
        self.window.overlay.close_overlay()
        self.window.set_rows([], {})
        self.window.set_connection(p.url or "未配置服务器",
                                   f"{p.username or '未登录'} · 未连接", "")
        self.window.set_latency(None)
        self.window.set_logged_in(False)
        self.window.set_status("未连接：点连接卡片上的「登录」重新登录")
        message = "已退出登录，本机令牌与密钥已清除"
        if old_client is not None:
            try:
                state = copy.deepcopy(old_client.state)
                if state is not None:
                    base_url = old_client.base_url
                    options = dict(cafile=old_client.cafile, pins=list(old_client.pins),
                                   allow_insecure_http=old_client.allow_insecure_http,
                                   client_type=old_client.client_type, device_id=old_client.device_id,
                                   device_name=old_client.device_name, timeout=old_client.timeout,
                                   use_system_proxy=old_client.session.trust_env)

                    def revoke():
                        try:
                            client = ClipSyncClient(base_url, **options)
                            client.state = state
                            client.logout()
                        except Exception as exc:
                            self.log.warning("后台撤销旧会话失败：%s", exc)

                    threading.Thread(target=revoke, daemon=True).start()
                    message += "；服务端会话将在后台尝试撤销"
            except Exception as exc:
                self.log.warning("准备或启动后台撤销失败：%s", exc)
                message += "；服务端会话未能启动撤销，请检查日志"
        self._report(parent, message)

    # ------------------------------------------------------------------ 刷新
    def auto_refresh_history(self):
        if (not self.client or self._quitting or not self.settings.auto_history_sync
                or getattr(self, "_history_refresh_token", None) is not None
                or getattr(self, "_manual_refresh_tokens", set())):
            return
        self.refresh(automatic=True)

    def refresh(self, automatic=False):
        if not self.client:
            if not automatic:
                self.bootstrap()
            return
        token = object()
        history_epoch = getattr(self, "_history_epoch", 0)
        if automatic:
            self._history_refresh_token = token
        else:
            if not hasattr(self, "_manual_refresh_tokens"):
                self._manual_refresh_tokens = set()
            self._manual_refresh_tokens.add(token)
        limit = self.settings.history_limit
        client = self.client
        generation = self._auth_generation
        self._refresh_generation = getattr(self, "_refresh_generation", 0) + 1
        refresh_generation = self._refresh_generation

        def current():
            return (client is self.client and generation == self._auth_generation
                    and refresh_generation == self._refresh_generation)

        def work():
            items = client.list_items(limit=limit)
            previews = client.previews(items)
            quota = client.me().get("quota", {})
            return items, previews, quota

        def finish():
            if automatic and self._history_refresh_token is token:
                self._history_refresh_token = None
            elif not automatic:
                self._manual_refresh_tokens.discard(token)
            return current() and (not automatic or (self.settings.auto_history_sync
                    and history_epoch == getattr(self, "_history_epoch", 0)))

        def done(result):
            if finish():
                self._on_refreshed(result)

        def failed(error):
            if finish():
                if automatic:
                    self.log.warning("自动刷新历史失败：%s", error)
                else:
                    self._handle_error(error, "刷新失败")

        self.pool.submit(work, on_done=done, on_error=failed)

    def _on_refreshed(self, payload):
        items, previews, quota = payload
        self.window.set_rows(items, previews)
        used = int(quota.get("used_bytes", 0) or 0)
        mx = int(quota.get("max_bytes", 0) or 0)
        st = getattr(self.client, "state", None)
        # 用真实单位而不是一律按 MB 取一位小数：几十 KB 的用量以前会显示成「0.0 MB」
        used_text = human_size_short(used)
        quota_text = f"已用 {used_text} / {human_size_short(mx)}" if mx else f"已用 {used_text}"
        self.window.set_connection(
            self.profile().url,
            f"{getattr(st, 'username', '') or self.profile().username} · {len(items)} 条",
            quota_text)
        self.window.set_logged_in(True)
        self.set_phase("就绪")

    # ------------------------------------------------------------------ 上传
    def upload_clipboard_manual(self):
        if not self._ensure():
            return
        try:
            cap = cb.capture(max_file_bytes=None)
        except Exception as exc:
            self._handle_error(exc, "读取剪贴板失败")
            return
        if cap is None:
            self.flash("剪贴板为空或不支持的内容", level="warn")
            return
        self._upload_captured(cap, manual=True)

    def upload_file_dialog(self):
        if not self._ensure():
            return
        client = self.client
        generation = self._auth_generation
        path, _ = QFileDialog.getOpenFileName(self.window, "选择要上传的文件")
        if not path or client is not self.client or generation != self._auth_generation:
            return
        try:
            cap = cb.capture_file(path)
        except Exception as e:
            dialog.error(self.window, "读不到这个文件", str(e))
            return
        self._upload_captured(cap)

    def _clipboard_changed(self):
        self._clipboard_revision += 1
        if self._sync_capture_pending is not None and not self.app.clipboard().ownsClipboard():
            self._sync_capture_pending = None

    def _sync_failure(self, err):
        message = str(err)
        now = time.monotonic()
        if message != self._sync_error or now - self._sync_error_time >= 60:
            self.log.warning("自动同步失败：%s", message)
            self.set_phase(f"自动同步失败：{message}", error=True)
            self._sync_error, self._sync_error_time = message, now

    def auto_sync_tick(self):
        client = self.client
        if not self._sync_enabled or not self.settings.auto_sync or not client or self._quitting:
            return
        identity = (self._auth_generation, client, self._profile_sig(self.profile()))
        if identity != self._sync_identity:
            self._sync_identity = identity
            self._sync_anchor = None
            self._sync_time = None
        if self._sync_token is not None:
            return
        token = object()
        self._sync_token = token
        epoch = self._sync_epoch
        revision = self._clipboard_revision
        anchor, timestamp = self._sync_anchor, self._sync_time

        def current():
            return (self._sync_token is token and self._sync_enabled and self.settings.auto_sync
                    and not self._quitting and self._sync_epoch == epoch
                    and self._auth_generation == identity[0] and self.client is client
                    and self._profile_sig(self.profile()) == identity[2])

        def work():
            try:
                items = client.list_items_for_sync()
            except ApiError as exc:
                if exc.status == 404:
                    raise RuntimeError("服务端不支持自动同步，请升级服务端") from exc
                raise
            if not items:
                return None
            latest = items[0]
            if anchor is not None:
                if latest.id == anchor or latest.created_at < timestamp:
                    return None
                if latest.created_at == timestamp and not any(i.id == anchor for i in items[1:]):
                    raise RuntimeError("无法确定同秒条目的先后顺序，已暂停接收以保护剪贴板")
            return latest, client.download(latest.id)

        def done(result):
            valid = current()
            if self._sync_token is token:
                self._sync_token = None
            if not valid:
                return
            if self._sync_error is not None:
                self._sync_error = None
                self.set_phase("就绪")
            if result is None:
                return
            meta, payload = result
            if revision != self._clipboard_revision:
                self._sync_anchor, self._sync_time = meta.id, meta.created_at
                return
            try:
                if payload.kind not in (framing.KIND_TEXT, framing.KIND_IMAGE, framing.KIND_FILE):
                    raise ValueError("不支持的内容类型")
                if not cb.set_clipboard(payload.kind, payload.body, payload.name, payload.mime):
                    raise ValueError("剪贴板内容格式不支持或数据损坏")
                self._sync_capture_pending = self._clipboard_revision
                self._sync_anchor, self._sync_time = meta.id, meta.created_at
                cap = cb.capture(max_file_bytes=None)
                if cap is not None:
                    self.last_sig = cap.signature()
                    self._sync_capture_pending = None
            except Exception as exc:
                self._sync_failure(exc)

        def failed(err):
            valid = current()
            if self._sync_token is token:
                self._sync_token = None
            if valid:
                self._sync_failure(err)

        self.pool.submit(work, on_done=done, on_error=failed)

    def auto_tick(self):
        if not self.settings.auto_upload or not self.client or self.busy:
            return
        if self._sync_capture_pending is not None:
            try:
                cap = cb.capture(max_file_bytes=None)
                if cap is None:
                    return
                self.last_sig = cap.signature()
                self._sync_capture_pending = None
            except Exception as exc:
                self._sync_failure(exc)
            return
        try:
            cap = cb.capture(max_file_bytes=self.settings.auto_max_bytes)
        except Exception as exc:
            message = str(exc)
            if getattr(self, "_clipboard_error", None) != message:
                self._clipboard_error = message
                self.log.warning("自动读取剪贴板失败：%s", message)
                self.set_phase(f"读取剪贴板失败：{message}", error=True)
            return
        self._clipboard_error = None
        if cap is None:
            return
        kind_ok = ((cap.kind == framing.KIND_TEXT and self.settings.auto_upload_text)
                   or (cap.kind == framing.KIND_IMAGE and self.settings.auto_upload_image)
                   or (cap.kind == framing.KIND_FILE and self.settings.auto_upload_file))
        if not kind_ok:
            return
        sig = cap.signature()
        if sig == self.last_sig:
            return
        if len(cap.data) > self.settings.auto_max_bytes:
            return
        self._upload_captured(cap, manual=False)

    def _upload_captured(self, cap: cb.Captured, manual: bool = True):
        self.busy = True
        upload_token = object()
        self._upload_token = upload_token
        client = self.client
        generation = self._auth_generation
        sig = cap.signature()
        revision = self._clipboard_revision
        ttl = self.settings.default_ttl
        thumb = None
        if cap.kind == framing.KIND_IMAGE and self.settings.thumbnails:
            thumb = cb.make_thumbnail(cap.data)

        def work():
            if cap.kind == framing.KIND_TEXT:
                return client.upload_text(cap.data.decode("utf-8", errors="replace"), ttl=ttl)
            if cap.kind == framing.KIND_IMAGE:
                return client.upload_image(cap.data, name=cap.name or "clipboard.png",
                                                mime=cap.mime or "image/png", thumb=thumb,
                                                width=cap.width, height=cap.height, ttl=ttl)
            return client.upload_file(cap.data, name=cap.name or "file.bin",
                                           mime=cap.mime or "application/octet-stream", ttl=ttl)

        def done(meta):
            if self._upload_token is upload_token:
                self.busy = False
                self._upload_token = None
            if client is not self.client or generation != self._auth_generation:
                return
            if revision == self._clipboard_revision:
                self.last_sig = sig
            label = {framing.KIND_TEXT: "文本", framing.KIND_IMAGE: "图片", framing.KIND_FILE: "文件"}[cap.kind]
            # 结果用提示条（状态栏只放「当前状态」）。自动上传不弹，否则剪贴板一动就吵。
            if manual:
                self.flash(f"已上传{label} · {human_size(len(cap.data))}", level="ok")
            self.refresh()

        def failed(e):
            if self._upload_token is upload_token:
                self.busy = False
                self._upload_token = None
            if client is self.client and generation == self._auth_generation:
                self._handle_error(e, "上传失败")

        self.window.set_status("正在加密并上传…")
        self.pool.submit(work, on_done=done, on_error=failed)

    # ------------------------------------------------------------------ 下载 / 管理
    def fetch_selected(self):
        self.fetch_item(self.window.selected_id())

    def fetch_item(self, item_id):
        if not item_id or not self._ensure():
            return
        client = self.client
        generation = self._auth_generation
        if getattr(sys, "_clipsync_dev", False) and not dialog.confirm(
                self.window, "共享剪贴板提示",
                "系统剪贴板与正式版共享，复制内容可能触发正式版自动上传。是否继续？", "继续"):
            return
        if client is not self.client or generation != self._auth_generation or self._quitting:
            return

        def work():
            return client.download(item_id)

        def done(payload):
            if client is not self.client or generation != self._auth_generation:
                return
            try:
                ok = cb.set_clipboard(payload.kind, payload.body, payload.name, payload.mime)
            except Exception as e:
                self._handle_error(str(e), "写入剪贴板失败")
                return
            if not ok:
                self._handle_error("图片格式不支持或数据损坏", "写入剪贴板失败")
                return
            # 图片重新编码、文件名清理后，签名须以实际剪贴板内容为准。
            self._sync_capture_pending = self._clipboard_revision
            try:
                cap = cb.capture(max_file_bytes=None)
                if cap is not None:
                    self.last_sig = cap.signature()
                    self._sync_capture_pending = None
            except Exception as exc:
                self._sync_failure(exc)
            label = {framing.KIND_TEXT: "文本", framing.KIND_IMAGE: "图片", framing.KIND_FILE: "文件"}[payload.kind]
            if payload.kind == framing.KIND_FILE and ok:
                self.flash(f"{label}已取回，文件引用已放入剪贴板（{payload.name}）", level="ok")
            else:
                self.flash(f"{label}已复制到剪贴板", level="ok")

        self.window.set_status("正在下载并解密…")
        self.pool.submit(work, on_done=done, on_error=lambda e: self._handle_error(e, "下载失败") if client is self.client and generation == self._auth_generation else None)

    def cancel_preview(self):
        """使尚未完成的预览失效，并恢复被预览占用的状态栏。"""
        self._preview_request += 1
        previous, self._preview_previous_status = self._preview_previous_status, None
        if previous is not None and self.window.lbl_phase.text() == "正在取回预览…":
            self.window.set_status(previous)

    def preview_item(self, item_id: str, kind: int):
        """双击「内容预览」：把正文取回来在浮层里看全文 / 看大图。

        列表里只有 60px 缩略图和 240 字摘要，所以这里必须真下载一次（按需，点开才拉）。
        复制操作由列表中的独立按钮触发。
        """
        self.cancel_preview()
        request = self._preview_request
        if not self._ensure():
            self.window.overlay.close_overlay()
            return
        client = self.client
        generation = self._auth_generation
        self._preview_previous_status = self.window.lbl_phase.text()
        self.window.set_status("正在取回预览…")

        def current():
            if request != self._preview_request:
                return False
            if client is not self.client or generation != self._auth_generation or self._quitting or not self.window.isVisible():
                self.cancel_preview()
                return False
            return True

        def work():
            return client.download(item_id)

        def done(payload):
            if not current():
                return
            self.cancel_preview()
            if payload.kind == framing.KIND_TEXT:
                self.window.overlay.show_text(payload.text())
                return
            if framing.display_kind(payload.kind, payload.name, payload.mime) == framing.KIND_IMAGE:
                pm = QPixmap()
                if pm.loadFromData(payload.body) and not pm.isNull():
                    self.window.overlay.show_image(pm)
                else:
                    self.window.overlay.show_text("这张图片解不出来（格式不支持或数据损坏）")
                return
            self.window.overlay.close_overlay()

        def failed(err):
            if not current():
                return
            self.cancel_preview()
            self.window.overlay.close_overlay()
            self.flash(f"预览失败：{err}", level="warn")

        self.pool.submit(work, on_done=done, on_error=failed)

    def save_selected(self):
        ids = self.window.selected_ids()
        if len(ids) != 1 or not self._ensure():
            return
        item_id = ids[0]
        if not item_id:
            return
        client = self.client
        generation = self._auth_generation
        selection_generation = self.window._selection_generation
        self._save_request = getattr(self, "_save_request", 0) + 1
        request = self._save_request

        def current():
            return (not self._quitting and request == self._save_request
                    and client is self.client and generation == self._auth_generation
                    and selection_generation == self.window._selection_generation
                    and self.window.selected_id() == item_id)

        def work():
            return client.download(item_id)

        def done(payload):
            if not current():
                return
            path, _ = QFileDialog.getSaveFileName(self.window, "另存为", _suggested_save_name(payload))
            if not path or not current():
                return
            try:
                _atomic_save_as(path, payload.body, still_current=current)
            except Exception as e:
                self._handle_error(str(e), "保存失败")
                return
            self.flash(f"已保存到 {path}", level="ok")

        self.pool.submit(work, on_done=done, on_error=lambda e: self._handle_error(e, "下载失败") if current() else None)

    def save_to_storage(self):
        ids = self.window.selected_ids()
        if len(ids) == 1:
            self._save_selected_batch(paths.storage_dir(), ids)

    def save_batch_to_storage(self):
        ids = self.window.selected_ids()
        if len(ids) >= 2:
            self._save_selected_batch(paths.storage_dir(), ids)

    def save_selected_batch(self):
        ids = self.window.selected_ids()
        if len(ids) < 2 or not self._ensure():
            return
        client, generation = self.client, self._auth_generation
        selection_generation = self.window._selection_generation
        directory = QFileDialog.getExistingDirectory(self.window, "选择保存目录")
        if (directory and client is self.client and generation == self._auth_generation
                and selection_generation == self.window._selection_generation
                and set(ids) == set(self.window.selected_ids())):
            self._save_selected_batch(directory, ids)

    def _save_selected_batch(self, directory, ids=None):
        ids = tuple(ids if ids is not None else self.window.selected_ids())
        if not ids or not self._ensure():
            return
        client, generation = self.client, self._auth_generation

        def work():
            os.makedirs(directory, exist_ok=True)
            saved, failures = [], []
            stopped = 0
            for index, item_id in enumerate(ids):
                if self._quitting or self.client is not client or self._auth_generation != generation:
                    stopped = len(ids) - index
                    break
                path = None
                try:
                    payload = client.download(item_id)
                    if self._quitting or self.client is not client or self._auth_generation != generation:
                        stopped = len(ids) - index
                        break
                    name = _suggested_save_name(payload)
                    stem, ext = os.path.splitext(name)
                    n = 0
                    while True:
                        candidate = os.path.join(directory, name if n == 0 else f"{stem} ({n}){ext}")
                        try:
                            f = open(candidate, "xb")
                            path = candidate
                            break
                        except FileExistsError:
                            n += 1
                    with f:
                        f.write(payload.body)
                    saved.append(path)
                except Exception as exc:
                    if path is not None:
                        try:
                            os.unlink(path)
                        except OSError:
                            pass
                    failures.append(f"{item_id}: {exc}")
            return saved, failures, stopped

        def done(result):
            saved, failures, stopped = result
            if stopped or client is not self.client or generation != self._auth_generation or self._quitting:
                summary = f"账号已切换或程序退出：已保存 {len(saved)} 项，失败 {len(failures)} 项，未处理 {stopped} 项"
                if failures:
                    self._handle_error("\n".join(failures), summary)
                else:
                    self.flash(summary, level="warn")
            else:
                if failures:
                    self._handle_error("\n".join(failures), f"已保存 {len(saved)} 项，失败 {len(failures)} 项")
                else:
                    self.flash(f"已保存 {len(saved)} 项到 {directory}", level="ok")

        self.pool.submit(work, on_done=done,
                         on_error=lambda e: self._handle_error(e, "保存失败，部分条目可能已保存")
                         if client is self.client and generation == self._auth_generation else None)

    def open_storage_dir(self):
        path = paths.storage_dir()
        os.makedirs(path, exist_ok=True)
        logging_setup.open_path(path)
        self._report(None, f"存储目录：{path}")

    def extend_selected(self, seconds: int = 86400):
        ids = self.window.selected_ids()
        if len(ids) != 1 or not self._ensure():
            return
        item_id = ids[0]
        if not item_id:
            return

        client = self.client
        generation = self._auth_generation
        self.pool.submit(lambda: client.extend(item_id, seconds),
                         on_done=lambda m: (self.flash("有效期已延长", level="ok"), self.refresh()) if client is self.client and generation == self._auth_generation else None,
                         on_error=lambda e: self._handle_error(e, "延长失败") if client is self.client and generation == self._auth_generation else None)

    def delete_one(self):
        if len(self.window.selected_ids()) == 1:
            self.delete_selected()

    def delete_batch(self):
        if len(self.window.selected_ids()) >= 2:
            self.delete_selected()

    def delete_selected(self):
        item_ids = tuple(self.window.selected_ids())
        if not item_ids or getattr(self, "_history_busy", False) or not self._ensure():
            return
        client = self.client
        generation = self._auth_generation

        def confirm():
            if getattr(self, "_history_busy", False):
                return
            if (client is not self.client or generation != self._auth_generation
                    or set(self.window.selected_ids()) != set(item_ids)):
                self.flash("账号或选择已变化，删除已取消，请重新选择后重试。", level="warn")
                return
            self._history_busy = True

            def done(result):
                self._history_busy = False
                count, failures, stopped = result
                if stopped or client is not self.client or generation != self._auth_generation or self._quitting:
                    summary = f"账号已切换或程序退出：已删除 {count} 项，失败 {len(failures)} 项，未处理 {stopped} 项"
                    if failures:
                        self._handle_error("\n".join(failures), summary)
                    else:
                        self.flash(summary, level="warn")
                else:
                    if failures:
                        self._handle_error("\n".join(failures), f"已删除 {count} 项，失败 {len(failures)} 项")
                    else:
                        self.flash(f"已删除 {count} 项", level="ok")
                    self.refresh()

            def error(e):
                self._history_busy = False
                if client is self.client and generation == self._auth_generation:
                    # 使操作失败前发出的刷新失效，避免旧结果覆盖错误提示。
                    self._refresh_generation = getattr(self, "_refresh_generation", 0) + 1
                    self._handle_error(e, "删除失败，部分条目可能已删除")
                    self.refresh()

            def work():
                count, failures, stopped = 0, [], 0
                for index, item_id in enumerate(item_ids):
                    if self._quitting or self.client is not client or self._auth_generation != generation:
                        stopped = len(item_ids) - index
                        break
                    try:
                        client.delete(item_id)
                        count += 1
                    except Exception as exc:
                        failures.append(f"{item_id}: {exc}")
                return count, failures, stopped

            try:
                self.pool.submit(work, on_done=done, on_error=error)
            except Exception as e:
                error(e)

        self.window.request_history_confirmation(confirm, item_ids)

    def clear_all(self):
        if getattr(self, "_history_busy", False) or not self._ensure():
            return
        client = self.client
        generation = self._auth_generation

        def confirm():
            if getattr(self, "_history_busy", False):
                return
            if client is not self.client or generation != self._auth_generation:
                self.flash("账号或服务器已变化，清空已取消，请检查后重试。", level="warn")
                return
            self._history_busy = True

            def done(result):
                self._history_busy = False
                if client is self.client and generation == self._auth_generation:
                    self.flash(f"已清空 {result.get('removed', 0)} 条", level="ok")
                    self.refresh()

            def error(e):
                self._history_busy = False
                if client is self.client and generation == self._auth_generation:
                    self._refresh_generation = getattr(self, "_refresh_generation", 0) + 1
                    self._handle_error(e, "清空失败")

            try:
                self.pool.submit(lambda: client.clear_all(), on_done=done, on_error=error)
            except Exception as e:
                error(e)

        self.window.request_history_confirmation(confirm)

    # ------------------------------------------------------------------ 设置
    def save_settings(self):
        self.settings.save(self.settings_path)

    def apply_settings(self):
        s = self.settings
        if self.sync_timer.interval() != s.auto_sync_interval_seconds * 1000:
            self.sync_timer.setInterval(s.auto_sync_interval_seconds * 1000)
        if self.history_timer.interval() != s.history_sync_interval_seconds * 1000:
            self.history_timer.setInterval(s.history_sync_interval_seconds * 1000)
        enabled = bool(getattr(s, "auto_sync", False))
        if enabled != self._sync_enabled:
            self._sync_enabled = enabled
            self._sync_epoch += 1
            if enabled:
                self._sync_identity = None
                self.sync_timer.start()
                self.auto_sync_tick()
            else:
                self.sync_timer.stop()
        history_enabled = bool(s.auto_history_sync)
        if history_enabled != getattr(self, "_history_enabled", False):
            self._history_enabled = history_enabled
            self._history_epoch = getattr(self, "_history_epoch", 0) + 1
            if history_enabled:
                self.history_timer.start()
                self.auto_refresh_history()
            else:
                self.history_timer.stop()
        self.clip_timer.setInterval(max(200, s.auto_debounce_ms))
        if s.auto_upload:
            self.clip_timer.start()
        else:
            self.clip_timer.stop()
        self.window.sync_auto_state(s.auto_upload)
        self.window.sync_checks(s.auto_upload, s.thumbnails, s.minimize_to_tray)
        self.window.menu_builder.set_upload_hotkey(s.hotkey)
        self.tray_builder.set_upload_hotkey(s.hotkey)
        # 状态栏右侧：当前生效的运行参数（规范 §六）
        self.window.set_params(
            f"{self.profile().url or '未配置服务器'}　自动上传 {'开' if s.auto_upload else '关'}"
            f"　默认有效期 {human_remain(s.default_ttl)}")

        # 服务器参数被改过（设置页「编辑」）→ 立刻按新配置重连，别让卡片停在旧连接上
        if (self.client is not None and self._client_sig is not None
                and self._client_sig != self._profile_sig(self.profile())):
            self._rebind_client()
        elif self.client is None:
            p = self.profile()
            self.window.set_connection(p.url or "未配置服务器",
                                       f"{p.username or '未登录'} · 未连接", "")
            self.window.set_server_version(p.server_version, 0)
            self.window.set_logged_in(False)

        # 遮罩开关变了：用缓存的行数据重画（不重新拉网络）
        if self._mask_state != bool(s.mask_text_preview):
            self._mask_state = bool(s.mask_text_preview)
            self.window.set_rows(self.window.items, self.window.previews)

        self._sync_latency_timer()
        if not self._hotkey_suspended:
            self.resume_hotkey()
        autostart_result = self._set_autostart(s.start_with_windows)
        self.window.sync_startup_state(registry.is_autostart_enabled(), s.start_mode)
        return autostart_result

    # ------------------------------------------------------------------ 全局热键
    def resume_hotkey(self):
        """按当前设置注册全局热键（先摘掉旧的，避免重复注册失败）。"""
        self._hotkey_suspended = False
        s = self.settings
        self.window.menu_builder.set_upload_hotkey(s.hotkey)
        self.tray_builder.set_upload_hotkey(s.hotkey)
        self.hotkeys.uninstall(self.app)
        if not s.hotkey:
            return
        # 只需要一个能收 WM_HOTKEY 的 HWND，**不要 show()** ——
        # 以前这里 show() 了一下，结果每次应用设置都弹出一个空白小窗口
        hwnd = int(self.hidden.winId())
        if not self.hotkeys.install(self.app, hwnd, [s.hotkey], self.upload_clipboard_manual):
            if self.hotkeys.error:
                self.window.set_status(f"热键未启用：{self.hotkeys.error}")

    def suspend_hotkey(self):
        """临时摘掉全局热键。

        打开设置面板时必须先摘：RegisterHotKey 是**系统级**拦截，
        你在输入框里按 Ctrl+Alt+V 会被系统直接吃掉，输入框永远录不到这三个键
        （现象就是「只能录到两个键」，比如只剩 Ctrl+V）。

        挂起期间 apply_settings 也不会把它装回去 —— 设置框里点「切换到此服务器」
        就会走一次 apply_settings，否则热键会在面板还开着的时候被系统抢回去。
        """
        self._hotkey_suspended = True
        self.hotkeys.uninstall(self.app)

    def toggle_auto_upload(self, checked: bool = None):
        if checked is None:
            checked = not self.settings.auto_upload
        self.set_auto_upload(bool(checked))

    # ------------------------------------------------------------------ 菜单勾选项
    def on_menu_check(self, group: str, on: bool):
        """查看菜单里的可勾选项（规范 §五.4：菜单与设置是同一状态的两个视图）。"""
        if group == "auto":
            self.set_auto_upload(on)
        elif group == "history-sync":
            self.settings.auto_history_sync = bool(on)
            self.save_settings()
            self.apply_settings()
            self.flash(f"自动同步历史已{'开启' if on else '关闭'}")
        elif group == "thumb":
            self.set_thumbnails(on)
        elif group == "tray":
            self.set_minimize_to_tray(on)

    def set_auto_upload(self, on: bool):
        if (getattr(sys, "_clipsync_dev", False) and on and not self.settings.auto_upload
                and not dialog.confirm(self.window, "开发版同步风险", "自动上传会读取系统剪贴板并修改共享服务器的数据，可能影响正式版及其他设备。设置会在下次启动后继续生效。", "仍要开启")):
            self.window.sync_checks(self.settings.auto_upload, self.settings.thumbnails, self.settings.minimize_to_tray)
            return
        self.settings.auto_upload = bool(on)
        self.save_settings()
        self.apply_settings()
        self.flash(f"自动上传已{'开启' if on else '关闭'}")

    def set_thumbnails(self, on: bool):
        self.settings.thumbnails = bool(on)
        self.save_settings()
        self.window.sync_checks(self.settings.auto_upload, on, self.settings.minimize_to_tray)
        self.flash("已显示图片缩略图" if on else "已隐藏图片缩略图")
        self.refresh()

    def set_minimize_to_tray(self, on: bool):
        self.settings.minimize_to_tray = bool(on)
        self.save_settings()
        self.window.sync_checks(self.settings.auto_upload, self.settings.thumbnails, on)
        self.flash("关闭窗口将退出程序" if not on else "关闭窗口后驻留托盘")

    def open_settings(self, tab: int = 0):
        dlg = SettingsDialog(self.window, self.settings, self)
        if tab:
            dlg.tabs.setCurrentIndex(tab)
        dlg.exec()

    def open_about(self):
        AboutDialog(self.window).exec()

    def open_logs(self, parent=None):
        path = logging_setup.open_log_dir()
        self._report(parent, f"日志目录：{path}")

    def open_config_dir(self, parent=None):
        """工具 → 打开配置目录：配置与 exe 同目录（规范 §十）。"""
        path = paths.config_dir()
        logging_setup.open_path(path)
        self._report(parent, f"配置目录：{path}")

    def open_data_dir(self, parent=None):
        path = paths.data_dir()
        logging_setup.open_path(path)
        self._report(parent, f"数据目录：{path}")

    def clear_cache(self, parent=None):
        """工具 → 清除缓存：只删可重建的 cache 与 temp，绝不动 vault。"""
        if parent is None or parent is self.window:
            self.window.request_cache_confirmation(lambda: self._clear_cache_confirmed(parent))
            return
        if dialog.confirm(parent, "清除缓存", "缓存和临时文件将被删除，剪贴板当前引用的文件会保留。", "清除", danger=True):
            self._clear_cache_confirmed(parent)

    def _clear_cache_confirmed(self, parent=None):
        import shutil

        md = QApplication.clipboard().mimeData()
        references = [os.path.normcase(os.path.realpath(u.toLocalFile())) for u in md.urls() if u.isLocalFile()] if md and md.hasUrls() else []
        # 临时目录位于 Cache 下，只遍历父目录一次，避免清理后重复访问已删除的子目录。
        targets = [paths.cache_dir()]
        freed = 0
        errors = []
        for t in targets:
            try:
                entries = os.listdir(t)
            except OSError as exc:
                errors.append(f"{t}：{exc}")
                continue
            for name in entries:
                p = os.path.join(t, name)
                normalized = os.path.normcase(os.path.realpath(p))
                if any(ref == normalized or ref.startswith(normalized + os.sep) for ref in references):
                    continue
                try:
                    size = _size_of(p)
                    if os.path.isdir(p) and not os.path.islink(p):
                        shutil.rmtree(p)
                    else:
                        os.remove(p)
                    freed += size
                except OSError as exc:
                    errors.append(f"{p}：{exc}")
        if errors:
            self._report(parent, f"部分缓存未清除：{'；'.join(errors)}", level="warn")
        else:
            self._report(parent, f"已清除缓存（约 {freed / 1048576:.1f} MB），保留当前剪贴板引用", level="ok")

    def copy_email(self, parent=None):
        """帮助 → 作者邮箱：只复制，不打开邮件客户端。"""
        from PyQt6.QtGui import QGuiApplication

        QGuiApplication.clipboard().setText(EMAIL)
        self._report(parent, f"已复制邮箱：{EMAIL}")

    def _report(self, parent, text: str, level: str = "info"):
        """对话框使用提示条，主窗口使用短暂状态栏反馈。"""
        if parent is not None and parent is not self.window:
            toast.show(text, level=level, owner=parent, force=True)
        else:
            self.flash(text, level=level)

    def set_phase(self, text: str, error: bool = False):
        self.window.set_phase(text, error=error)

    # ------------------------------------------------------------------ 存储位置
    def change_storage_root(self, new_root: str) -> bool:
        """切换数据目录：搬运现有凭据，保存设置，然后重启生效。

        返回 True 表示确实发生了变化（调用方随后会重启程序）。
        """
        if getattr(sys, "_clipsync_dev", False):
            self.notify("数据目录未切换", "Dev 版本使用独立数据目录，不支持更改。", force=True, level="warn")
            return False
        new_root = (new_root or "").strip()
        old_root = paths.data_root()
        new_abs = os.path.abspath(os.path.expandvars(os.path.expanduser(new_root))) if new_root else paths.default_data_root()
        if os.path.normcase(new_abs) == os.path.normcase(old_root):
            self.settings.storage_root = new_root
            self.save_settings()
            return False
        if not paths.is_dir_writable(new_abs):
            self.notify("ClipSync", f"目录不可写：{new_abs}", force=True, level="warn")
            return False

        # 先把凭据搬过去，避免用户「换目录后要重新登录」
        try:
            moved = paths.move_dir_contents(old_root, new_abs, ["vault.json", "vault.json.key"])
            moved_stats = {name: os.stat(os.path.join(new_abs, name)) for name in moved}
        except Exception as exc:
            self.notify("数据目录未切换", f"凭据复制失败，原目录未修改：{exc}", force=True, level="warn")
            return False
        previous_root = self.settings.storage_root
        self.settings.storage_root = "" if os.path.normcase(new_abs) == os.path.normcase(paths.default_data_root()) else new_abs
        try:
            new_creds = CredentialStore(os.path.join(new_abs, "vault.json"))
            self.save_settings()
        except Exception as exc:
            self.settings.storage_root = previous_root
            for name in moved:
                try:
                    path = os.path.join(new_abs, name)
                    if os.path.samestat(os.stat(path), moved_stats[name]):
                        os.remove(path)
                except OSError as cleanup_error:
                    self.log.error("无法移除未采用的凭据副本 %s：%s", name, cleanup_error)
            self.notify("数据目录未切换", f"凭据检查或配置保存失败，原目录未修改：{exc}", force=True, level="warn")
            return False
        self.settings.apply_paths()
        paths.ensure_layout()

        # 立刻把保管库与日志切到新位置（其余部分重启后彻底生效）
        self.vault_path = paths.vault_file()
        self.creds = new_creds
        logging_setup.reconfigure()
        registry.write_env_notes(paths.data_root(), paths.config_dir())
        self.log.info("数据目录已切换到 %s（搬运：%s）", new_abs, moved or "无")
        return True

    def restart_app(self):
        """重启自己（切换存储目录、重载配置后使用）。"""
        from PyQt6.QtCore import QProcess

        args = [a for a in sys.argv[1:] if a not in ("--silent", "--minimized")
                and not a.startswith("--restart-parent-pid=")]
        args.append(f"--restart-parent-pid={os.getpid()}")
        if not paths.is_frozen():
            args = [os.path.join(paths.install_dir(), "main.py")] + args
        try:
            self._save_geometry()
            self.save_settings()
            started, _ = QProcess.startDetached(
                sys.executable, args, paths.install_dir() if paths.is_frozen() else os.getcwd())
            if not started:
                raise RuntimeError("无法启动新的进程")
        except Exception as exc:
            self.log.exception("重启失败")
            self.set_phase(f"重启失败：{exc}", error=True)
            if not self.silent:
                dialog.error(self.window, "重启失败", f"{exc}\n\n程序仍在运行，请稍后重试。")
            return
        # 旧进程保留互斥量直到退出；新进程等待旧进程终止后才参与单实例检查。
        self.quit()

    def test_profile(self, p: Profile, callback):
        snapshot = copy.deepcopy(p)
        sig = self._profile_sig(snapshot)
        generation = self._auth_generation
        device_id = self.settings.device_id

        def work():
            c = ClipSyncClient(snapshot.url, cafile=snapshot.cafile or None, pins=list(snapshot.pins),
                               allow_insecure_http=snapshot.allow_insecure_http,
                               device_id=device_id,
                               use_system_proxy=snapshot.use_system_proxy,
                               timeout=10.0)
            # 先量延迟再取信息：ping 打的是最轻的接口，取 min 已剔除 TLS 握手
            ms = c.ping()
            return c.server_info(), ms

        def current():
            return generation == self._auth_generation and sig == self._profile_sig(p)

        def done(payload):
            if not current():
                callback(None)
                return
            info, ms = payload
            callback(f"服务端可达：{info.name} v{info.version}（协议 v{info.protocol}）｜延迟 "
                     f"{fmt_latency(ms)}｜单条上限 "
                     f"{info.limits.get('max_item_bytes', 0) / 1048576:.1f} MB｜默认有效期 "
                     f"{info.limits.get('default_ttl_seconds', 0)} 秒")

        def failed(error):
            callback(f"连接失败：{error}" if current() else None)

        self.pool.submit(work, on_done=done, on_error=failed)

    # ------------------------------------------------------------------ 账号
    def change_password(self, old: str, new: str, parent=None):
        if not self._ensure():
            return

        client = self.client
        generation = self._auth_generation
        key = self.profile().key()

        def work():
            client.rekey(old, new)
            return client.state

        def done(st):
            if client is not self.client or generation != self._auth_generation:
                self.log.warning("服务器 %s 的密码已修改；会话已切换，请在该服务器重新登录", key)
                return
            self.creds.put(key, state_to_dict(st))
            if not self._quitting:
                self._report(parent, "密码已修改（已加密的历史内容不受影响）", level="ok")

        self.pool.submit(work, on_done=done,
                         on_error=lambda e: self._handle_error(e, "修改失败", parent=parent) if not self._quitting and client is self.client and generation == self._auth_generation else None,
                         finish_on_shutdown=True)

    def show_devices(self, parent):
        if not self._ensure():
            return

        client = self.client
        generation = self._auth_generation

        def work():
            return client.devices()

        def done(res):
            if client is not self.client or generation != self._auth_generation:
                return
            lines = []
            for d in res:
                state = "当前" if d.get("current") else ("已撤销" if d.get("revoked") else "正常")
                lines.append(f"{d['id'][:12]}…  {d['platform']:<8}{d['name'][:24]:<26}{state}")
            dialog.info(parent, "已登录设备", "\n".join(lines) or "无", icon="server")

        self.pool.submit(work, on_done=done,
                         on_error=lambda e: self._handle_error(e, "查询失败", parent=parent) if client is self.client and generation == self._auth_generation else None)

    # ------------------------------------------------------------------ 杂项
    def _ensure(self) -> bool:
        if self.client:
            return True
        self.bootstrap()
        return False

    def _handle_error(self, err, title="出错了", parent=None):
        msg = str(err)
        owner = parent if parent is not None else self.window
        self.set_phase(f"{title}：{msg}", error=True)
        need_relogin = any(k in msg for k in ("401", "invalid_session", "session_expired", "device"))
        if need_relogin:
            self._auth_generation += 1
            self.client = None
            self._client_sig = None
            self._client_creds_key = None
            if self._is_background():
                self.log.warning("%s：%s（需要重新登录）", title, msg)
                self.notify("ClipSync 需要重新登录", "登录状态已失效，请右键托盘图标 → 账号 / 服务器",
                            level="warn")
                return
            dialog.error(owner, title, msg + "\n\n请重新登录。")
            self.open_login(first=True)
            return
        if self._is_background():
            self.log.warning("%s：%s", title, msg)
            self.notify(title, msg, level="warn")
            return
        if owner is not self.window:
            dialog.error(owner, title, msg)

    # ------------------------------------------------------------------ 开机启动
    def _set_autostart(self, on: bool):
        """让注册表与设置一致（顺带修正升级后 exe 路径变化导致的过期命令行）。"""
        if not sys.platform.startswith("win"):
            return
        result = registry.sync_autostart(bool(on), self.settings.autostart_flags())
        if result == "failed":
            self.log.warning("写入开机启动注册表项失败")
        return result


def _size_of(path: str) -> int:
    """目录 / 文件占用字节数（清缓存后报个数字给用户）。"""
    try:
        if os.path.isfile(path):
            return os.path.getsize(path)
        total = 0
        for root, _dirs, files in os.walk(path):
            for f in files:
                try:
                    total += os.path.getsize(os.path.join(root, f))
                except OSError:
                    pass
        return total
    except OSError:
        return 0


def _geometry_on_screen(widget) -> bool:
    """窗口恢复到可见屏幕内？（换了显示器/分辨率后不能把窗口丢到屏幕外）"""
    try:
        from PyQt6.QtWidgets import QApplication

        frame = widget.frameGeometry()
        for screen in QApplication.screens():
            if screen.availableGeometry().intersects(frame):
                return True
    except Exception:
        return True
    return False


class QWidget_Hidden:
    """用来承载热键的隐藏窗口（懒加载 Qt，避免 import 期创建）。"""

    def __init__(self):
        from PyQt6.QtWidgets import QWidget

        self._w = QWidget()
        self._w.setWindowTitle("ClipSync-Hotkey")
        self._w.resize(1, 1)

    def show(self):
        """只创建原生窗口句柄（HWND），**不真的显示**。

        以前这里是 `show()` 紧接 `hide()` —— 每次应用设置都会在屏幕上闪一个
        1×1 的小窗（用户看到的「奇怪的窗口」）。winId() 已经能建出 HWND，
        RegisterHotKey 需要的只是这个句柄。
        """
        self._w.winId()

    @property
    def winId(self):
        return self._w.winId


def attach_console() -> bool:
    """窗口化程序（无控制台）在命令行里被调用时，挂载父进程控制台以便输出。

    从资源管理器双击启动时可能没有父进程控制台。
    """
    if not (sys.platform.startswith("win") and getattr(sys, "frozen", False)):
        return True
    try:
        import ctypes

        ATTACH_PARENT_PROCESS = -1
        if ctypes.windll.kernel32.AttachConsole(ATTACH_PARENT_PROCESS):
            try:
                ctypes.windll.kernel32.SetConsoleOutputCP(65001)  # UTF-8
            except Exception:
                pass
            cp = ctypes.windll.kernel32.GetConsoleOutputCP()
            enc = f"cp{cp}" if cp and cp != 65001 else "utf-8"
            sys.stdout = open("CONOUT$", "w", encoding=enc, errors="replace")
            sys.stderr = sys.stdout
            return True
    except Exception:
        pass
    return False


def emit(text: str):
    """命令行输出到现有输出流或父进程控制台，不显示系统消息框。"""
    if os.environ.get("CLIPSYNC_NO_MSGBOX") != "1":
        attach_console()
    stream = sys.stdout if sys.stdout is not None else sys.stderr
    if stream is not None:
        print(text, file=stream)


def selftest() -> int:
    """打包后的自检：验证关键模块、资源与目录都可访问。返回 0 表示正常。"""
    # 图标渲染等功能需要 QApplication 先行存在（注意必须持有引用，否则会被立刻回收，
    # 后续 Qt 调用会触发 fatal）
    global _SELFTEST_APP
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PyQt6.QtWidgets import QApplication

    if QApplication.instance() is None:
        _SELFTEST_APP = QApplication([sys.argv[0]])

    problems = []
    from clipsync_win import version as runtime_version
    source_version = runtime_version._read_props_version()
    loaded_version = (runtime_version.VERSION_MAJOR, runtime_version.VERSION_MINOR,
                      runtime_version.VERSION_PATCH, runtime_version.VERSION_BUILD)
    if source_version == (0, 0, 0, 0) or loaded_version != source_version:
        problems.append("版本资源缺失、损坏或与已加载版本不一致")
    try:
        import PyQt6.QtCore  # noqa: F401
        import cryptography  # noqa: F401
        import requests  # noqa: F401

        from clipsync_core import crypto, framing  # noqa: F401
        from clipsync_core.client import ClipSyncClient  # noqa: F401
        from clipsync_win import clipboard, config, hotkey, paths, registry, ui, workers  # noqa: F401
        from clipsync_win.version import version_string  # noqa: F401
    except Exception as e:
        problems.append(f"模块导入失败: {e}")

    # 加密往返
    try:
        from clipsync_core import crypto as c

        dek = c.generate_dek()
        blob = c.seal(dek, b"hello", c.item_aad("u1", "i1"))
        if c.open_sealed(dek, blob, c.item_aad("u1", "i1")) != b"hello":
            problems.append("加密往返结果不一致")
        try:
            c.open_sealed(dek, blob, c.item_aad("u2", "i1"))
            problems.append("AAD 绑定失效：换用户仍能解密")
        except Exception:
            pass
    except Exception as e:
        problems.append(f"加密自检失败: {e}")

    # 目录可写（程序目录、配置、数据、日志、缓存、临时）
    for label, path in (("配置", paths.config_dir()), ("数据", paths.data_dir()),
                        ("日志", paths.log_dir()), ("缓存", paths.cache_dir()),
                        ("临时", paths.temp_dir())):
        if not paths.is_dir_writable(path):
            problems.append(f"{label}目录不可写: {path}")

    # 启动行为相关的配置一致性（开机启动参数、启动形态）
    try:
        from clipsync_win.config import START_MODES

        # 首次运行落盘默认 config.json（安装器「检测到本地已有配置」的前提）
        if Settings.ensure_default(paths.settings_file()):
            print(f"已写入默认配置：{paths.settings_file()}", flush=True)
        s = Settings.load(paths.settings_file())
        if s.start_mode not in START_MODES:
            problems.append(f"启动形态取值非法: {s.start_mode}")
        if not (registry.autostart_target("--silent").endswith("--silent")):
            problems.append("开机启动命令行拼接异常")
    except Exception as e:
        problems.append(f"设置读取失败: {e}")

    # 图标与日志
    try:
        icon = _app_icon()
        if icon.isNull():
            problems.append("图标资源缺失")
    except Exception as e:
        problems.append(f"图标加载失败: {e}")

    # 注册表读写（开机启动键；不改变现状，只验证可读）
    try:
        registry.is_autostart_enabled()
        registry.autostart_command()
    except Exception as e:
        problems.append(f"注册表访问失败: {e}")

    if problems:
        emit("自检发现问题：\n- " + "\n- ".join(problems))
        return 1
    emit(f"ClipSync {version_string()} 自检通过")
    return 0


def _parse_args(argv=None):
    p = argparse.ArgumentParser(
        prog="ClipSync",
        description="ClipSync 加密剪贴板同步客户端（Windows）",
    )
    p.add_argument("--restart-parent-pid", type=int, default=0, help=argparse.SUPPRESS)
    p.add_argument("--version", action="store_true", help="打印版本后退出")
    p.add_argument("--minimized", action="store_true",
                   help="启动后驻留托盘，不显示主窗口（关闭窗口时仍可回到托盘）")
    p.add_argument("--silent", action="store_true",
                   help="静默启动：驻留托盘，不显示窗口、不弹任何对话框与提示（开机自启动用）")
    p.add_argument("--open-logs", action="store_true", help="打开日志目录后退出")
    p.add_argument("--open-data", action="store_true", help="打开数据目录后退出")
    p.add_argument("--reset", action="store_true",
                   help="重置设置并清除当前数据目录中的令牌，保留数据目录和其他位置备份（不删除服务端数据）")
    p.add_argument("--verbose", action="store_true", help="输出调试级日志")
    p.add_argument("--selftest", action="store_true", help="运行环境自检后退出（打包验证用）")
    p.add_argument("--env", action="store_true",
                   help="打印安装环境信息（版本、路径、注册表状态）后退出")
    p.add_argument("--register-autostart", action="store_true",
                   help="登记开机启动后退出（供安装程序调用）")
    p.add_argument("--unregister-autostart", action="store_true",
                   help="取消开机启动后退出（供卸载程序调用）")
    return p.parse_args(argv)


def _reset_local_data() -> tuple:
    config = paths.settings_file()
    root = paths.data_root()
    vault = paths.vault_file()
    key = vault + ".key"

    # 保留当前数据目录，避免重置后直接加载默认目录留下的旧凭据；同时禁止旧版自动迁移。
    reset_settings = Settings(storage_root=root, legacy_vault_migration_enabled=False)
    try:
        reset_settings.save(config)
    except Exception as exc:
        return False, f"默认配置写入失败，未清除凭据：{exc}"

    try:
        os.remove(vault)
    except FileNotFoundError:
        pass
    except OSError as exc:
        return False, f"配置已重置，但无法删除凭据 {vault}：{exc}；密钥 {key} 保留。请重试。"
    try:
        os.remove(key)
    except FileNotFoundError:
        pass
    except OSError as exc:
        return False, f"配置已重置且保管库已删除，但密钥 {key} 删除失败：{exc}。请重试。"
    old_root = paths.default_data_root()
    return True, (f"已重置配置并清除当前数据目录的凭据：{root}。"
                  f"为避免恢复旧令牌，保留当前数据目录且不再自动迁移旧凭据；"
                  f"其他数据目录（包括原默认目录 {old_root}）和旧版备份未删除，服务端数据未删除。")


def _env_report() -> str:
    """安装/运行环境概览（排障与打包验证用）。"""
    from clipsync_win import version as V
    from clipsync_win.config import START_MODE_LABELS, Settings

    info = registry.read_install_info()
    settings = Settings.load(paths.settings_file())
    d = paths.describe()
    lines = [
        f"{V.APP_DISPLAY_NAME} {version_string()}  (build {V.version_quad()})",
        f"运行形态     : {'打包安装' if paths.is_frozen() else '源码运行'}",
        f"程序目录     : {paths.install_dir()}",
        f"可执行文件   : {os.path.abspath(sys.executable)}",
        f"配置目录     : {d['config']}"
        + ("（随安装目录）" if d["config_portable"] else f"（安装目录不可写，已回落到 {d['config_fallback']}）"),
        f"配置文件     : {d['settings']}",
        f"数据目录     : {d['data_root']}" + ("（自定义）" if d["data_root_custom"] else "（默认）"),
        f"凭据文件     : {d['vault']}",
        f"日志目录     : {d['logs']}",
        f"缓存目录     : {d['cache']}",
        f"临时目录     : {d['temp']}",
        f"启动形态     : {START_MODE_LABELS.get(settings.start_mode, settings.start_mode)}",
        f"互斥量       : {APP_MUTEX}",
        f"最低系统     : {MIN_WINDOWS_LABEL}",
        f"开机启动     : {'已启用' if registry.is_autostart_enabled() else '未启用'}"
        + (f"  → {registry.autostart_command()}" if registry.autostart_command() else ""),
    ]
    if info:
        lines.append(f"安装登记     : {info.get('DisplayVersion', '?')} @ {info.get('InstallLocation', '?')}")
    else:
        lines.append("安装登记     : 无（便携运行或未安装）")
    return "\n".join(lines)


def _existing_log_path(logger):
    for handler in logger.handlers:
        if isinstance(handler, logging.FileHandler):
            handler.flush()
            if os.path.isfile(handler.baseFilename):
                return handler.baseFilename
    return ""


def _early_startup_error(exc, silent: bool, command_line: bool):
    text = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
    log_path = ""
    candidates = []
    try:
        candidates.append(paths.error_log_file())
    except Exception:
        pass
    candidates.append(os.path.join(paths.default_data_root(), "logs", "startup-error.log"))
    for candidate in candidates:
        try:
            os.makedirs(os.path.dirname(candidate) or ".", exist_ok=True)
            with open(candidate, "a", encoding="utf-8") as f:
                f.write(f"\n===== {time.strftime('%Y-%m-%d %H:%M:%S')} =====\n{text}")
            log_path = candidate
            break
        except OSError:
            continue
    message = f"启动失败：{exc}"
    message += f"\n详细日志：{log_path}" if log_path else "\n无法写入启动错误日志，请检查目录权限。"
    emit(message)
    if not silent and not command_line:
        app = QApplication.instance() or QApplication(sys.argv)
        dialog.error(None, "ClipSync 启动失败", message, log_path=log_path)


def main(argv=None):
    args = _parse_args(argv)
    if args.restart_parent_pid:
        try:
            wait_for_restart_parent(args.restart_parent_pid)
        except (RuntimeError, OSError) as exc:
            command_line = any((args.selftest, args.version, args.env, args.open_logs, args.open_data,
                                args.reset, args.register_autostart, args.unregister_autostart))
            if command_line:
                _early_startup_error(exc, False, False)
            else:
                message = f"启动失败：{exc}"
                emit(message)
                if not args.silent:
                    app = QApplication.instance() or QApplication(sys.argv)
                    dialog.error(None, "ClipSync 启动失败", message)
            return 1

    if args.reset:
        guard = SingleInstanceGuard()
        acquired = False
        try:
            acquired = guard.mutex.acquire()
            if not acquired:
                emit("重置失败：客户端正在运行，请先退出。")
                return 1
            guard.check_legacy()
            paths.migrate_legacy(config_only=True)
            Settings.load(paths.settings_file())
            ok, message = _reset_local_data()
            emit(message)
            return 0 if ok else 1
        except Exception as exc:
            emit(f"重置失败：{exc}")
            return 1
        finally:
            if acquired:
                guard.release()

    if args.version and not args.selftest:
        emit(f"ClipSync {version_string()}")
        return 0

    command_line = any((args.selftest, args.env, args.open_logs, args.open_data,
                        args.register_autostart, args.unregister_autostart))
    silent = bool(args.silent)
    guard = None
    app = None
    if not command_line:
        _enable_dpi_awareness()
        app = QApplication(sys.argv)
        guard = SingleInstanceGuard()
        try:
            primary = guard.try_run(activate=not silent)
        except (RuntimeError, OSError) as exc:
            emit(f"单实例检查失败：{exc}")
            if not silent:
                dialog.error(None, "单实例检查失败", str(exc))
            return 1
        if not primary:
            return 0

    # 先定位数据目录，日志才可能写到用户自定义的位置（只读 settings.json，不建 GUI）
    try:
        paths.migrate_legacy(config_only=True)
        paths.bootstrap_from_settings()
    except Exception as exc:
        command_line = any((args.selftest, args.version, args.env, args.open_logs, args.open_data,
                            args.reset, args.register_autostart, args.unregister_autostart))
        _early_startup_error(exc, bool(args.silent), command_line)
        if guard:
            guard.release()
        return 1
    if args.selftest:
        return selftest()
    if args.env:
        emit(_env_report())
        return 0
    if args.open_logs:
        emit(f"日志目录：{logging_setup.log_dir()}")
        return 0
    if args.open_data:
        emit(f"数据目录：{paths.data_dir()}")
        logging_setup.open_path(paths.data_dir())
        return 0
    if args.register_autostart:
        ok = registry.set_autostart(True, "--silent")
        emit("已登记开机启动" if ok else "登记开机启动失败（可能需要检查权限）")
        return 0 if ok else 1
    if args.unregister_autostart:
        registry.set_autostart(False)
        emit("已取消开机启动")
        return 0

    log = logging_setup.setup(logging.DEBUG if args.verbose else logging.INFO)
    minimized = bool(args.minimized or silent)
    app.setQuitOnLastWindowClosed(False)
    app.setApplicationName(APP_NAME)
    # 不给 Qt 设显示名：Qt 会把它追加到 windowTitle 后面，
    # 窗口标题就成了「ClipSync 1.0.0 - ClipSync 加密剪贴板同步」。标题自己拼。
    app.setApplicationDisplayName("")
    app.setOrganizationName(PUBLISHER)
    app.setOrganizationDomain("clipsync.local")
    app.setApplicationVersion(version_string())
    if sys.platform.startswith("win"):
        try:
            import ctypes

            # 任务栏图标归组与通知来源，需与安装脚本、快捷方式保持一致
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(AUMID)
        except Exception:
            pass
    app.setWindowIcon(_app_icon())

    # 整页统一 Microsoft YaHei UI（规范 §七）：中文与西文同一个字体族，
    # 不写 Segoe 优先，否则 EPUB / Ctrl+O / 版本号会被 Segoe 接管，一眼就不是同一个程序。
    try:
        from PyQt6.QtGui import QFont

        app.setFont(QFont("Microsoft YaHei UI", 9))
    except Exception:
        pass

    # 配色由程序图标派生，写进全局样式表（规范 §三）
    theme.Theme.build(_app_icon())
    app.setStyleSheet(theme.Theme.stylesheet())

    ctrl = None
    error_dialog_open = False

    def _excepthook(exc_type, exc, tb):
        nonlocal error_dialog_open
        text = "".join(traceback.format_exception(exc_type, exc, tb))
        log.error("未处理异常:\n%s", text)
        # 崩溃转储失败时只链接实际可用的运行日志。
        log_path = ""
        try:
            candidate = paths.error_log_file()
            with open(candidate, "a", encoding="utf-8") as f:
                f.write(f"\n===== {time.strftime('%Y-%m-%d %H:%M:%S')} {version_string()} =====\n")
                f.write(text)
            log_path = candidate
        except Exception:
            log_path = _existing_log_path(log)
        detail = f"详细日志见：{log_path}" if log_path else "无法写入日志，请检查目录权限。"
        if ctrl is not None:
            ctrl.set_phase(f"出错：{exc}（{detail}）", error=True)
        if silent or error_dialog_open:
            return
        error_dialog_open = True
        try:
            dialog.error(ctrl.window if ctrl else None, "ClipSync 出错了",
                         f"{exc}\n\n{detail}", log_path=log_path)
        except Exception:
            log.exception("显示错误提示失败")
        finally:
            error_dialog_open = False

    sys.excepthook = _excepthook

    try:
        ctrl = Controller(app, minimized=minimized, silent=silent)
        ctrl.guard = guard
        app.aboutToQuit.connect(guard.shutdown)
        ctrl.start()
        guard.set_activation_handler(ctrl.show_window)
    except Exception:
        _excepthook(*sys.exc_info())
        guard.shutdown()
        return 1
    dwm.apply_dwm_titlebar(ctrl.window)
    log.info("ClipSync 启动完成（静默=%s，最小化=%s，托盘=%s，配置=%s，数据=%s）",
             silent, minimized, ctrl.tray_available, paths.config_dir(), paths.data_dir())
    return app.exec()


def _enable_dpi_awareness():
    """高 DPI 感知：避免在缩放显示器上界面模糊（必须在 QApplication 之前调用）。"""
    if not sys.platform.startswith("win"):
        return
    try:
        import ctypes

        # Per-Monitor V2（Win10 1703+）；失败再退回系统级
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)  # PROCESS_PER_MONITOR_DPI_AWARE
            return
        except Exception:
            pass
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass
    except Exception:
        pass


_ICON_CACHE = None
_SELFTEST_APP = None


def _app_icon():
    """程序图标：随程序分发的 resources/clipsync.ico（内含七档尺寸）。

    读不到 ico 时由 icons.app_icon() 退到 256 的 PNG，最后才用运行时绘制的占位图。
    """
    global _ICON_CACHE
    if _ICON_CACHE is not None:
        return _ICON_CACHE
    icon = icons.app_icon()
    _ICON_CACHE = icon if not icon.isNull() else make_icon(None, 64)
    return _ICON_CACHE


if __name__ == "__main__":
    sys.exit(main())
