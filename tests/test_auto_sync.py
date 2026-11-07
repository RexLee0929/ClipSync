import logging
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "client"), str(ROOT / "client" / "windows")]

from PyQt6.QtCore import QObject
from clipsync_core import framing
from clipsync_core.client import ApiError, ClipSyncClient, ItemMeta
from clipsync_win import app as appmod


class Pool:
    def __init__(self):
        self.jobs = []

    def submit(self, fn, *, on_done, on_error):
        self.jobs.append((fn, on_done, on_error))

    def complete(self, index=0):
        fn, done, failed = self.jobs[index]
        try:
            result = fn()
        except Exception as exc:
            failed(str(exc))
        else:
            done(result)


def meta(id, timestamp=100):
    return ItemMeta(id, 1, timestamp, 9999999999)


def payload(kind=framing.KIND_TEXT):
    return SimpleNamespace(kind=kind, body=b"remote", name="remote.jpg", mime="image/jpeg")


@pytest.fixture
def setup(monkeypatch, tmp_path):
    monkeypatch.setenv("CLIPSYNC_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("CLIPSYNC_DATA_DIR", str(tmp_path / "data"))
    c = appmod.Controller.__new__(appmod.Controller)
    QObject.__init__(c)
    c.settings = SimpleNamespace(auto_sync=True, auto_upload=True, auto_max_bytes=1000,
                                 auto_upload_text=True, auto_upload_image=True, auto_upload_file=True)
    c._sync_enabled = True
    c._sync_epoch = 0
    c._sync_token = None
    c._sync_identity = None
    c._sync_anchor = None
    c._sync_time = None
    c._sync_error = None
    c._sync_error_time = 0
    c._clipboard_revision = 0
    c._sync_capture_pending = None
    c._auth_generation = 1
    c._quitting = False
    c.busy = False
    c.last_sig = None
    c.log = logging.getLogger("test-auto-sync")
    c.set_phase = Mock()
    c.profile = lambda: "A"
    c._profile_sig = lambda p: p
    c.pool = Pool()
    c.app = SimpleNamespace(clipboard=lambda: SimpleNamespace(ownsClipboard=lambda: True))
    c.client = Mock()
    c.client.list_items_for_sync.return_value = [meta("one")]
    c.client.download.return_value = payload()
    clipboard = SimpleNamespace(value=None)
    def write(kind, body, name, mime):
        clipboard.value = appmod.cb.Captured(kind, b"captured", "clipboard.png" if kind == framing.KIND_IMAGE else "clean.bin")
        c._clipboard_changed()
        return True
    monkeypatch.setattr(appmod.cb, "set_clipboard", Mock(side_effect=write))
    monkeypatch.setattr(appmod.cb, "capture", lambda **kwargs: clipboard.value)
    return c, clipboard


def test_protocol():
    c = ClipSyncClient("https://example.com")
    c._request = Mock(return_value={"items": [{"id": "x", "size": 12, "created_at": 5, "expires_at": 9}]})
    assert c.list_items_for_sync()[0] == ItemMeta("x", 12, 5, 9)
    c._request.assert_called_once_with("GET", "/items/for-sync", params={"limit": 200})
    c._request.side_effect = ApiError("not found", status=404)
    with pytest.raises(ApiError):
        c.list_items_for_sync()
    assert c._request.call_count == 2
    c._request.side_effect = None
    c._request.return_value = {}
    with pytest.raises(ApiError):
        c.list_items_for_sync()


def test_initial_and_repeat(setup):
    c, _ = setup
    c.auto_sync_tick()
    c.auto_sync_tick()
    assert len(c.pool.jobs) == 1
    c.pool.complete()
    assert appmod.cb.set_clipboard.call_count == 1
    c.auto_sync_tick()
    c.pool.complete(1)
    assert appmod.cb.set_clipboard.call_count == 1


def test_disable_and_old_token(setup):
    c, _ = setup
    c.auto_sync_tick()
    c._sync_epoch += 1
    c._sync_enabled = False
    c.pool.complete()
    assert not appmod.cb.set_clipboard.called
    c._sync_enabled = True
    c.auto_sync_tick()
    new_token = c._sync_token
    c.pool.complete(0)
    assert c._sync_token is new_token
    c.pool.complete(1)
    assert appmod.cb.set_clipboard.call_count == 1


def test_switch_away_and_back(setup):
    c, _ = setup
    c.auto_sync_tick()
    c._auth_generation += 2
    c.pool.complete()
    assert not appmod.cb.set_clipboard.called


def test_local_copy_during_request(setup):
    c, _ = setup
    c.auto_sync_tick()
    c._clipboard_changed()
    c.pool.complete()
    assert not appmod.cb.set_clipboard.called
    c.auto_sync_tick()
    c.pool.complete(1)
    assert not appmod.cb.set_clipboard.called


@pytest.mark.parametrize("kind", [framing.KIND_IMAGE, framing.KIND_FILE])
def test_actual_clipboard_signature_prevents_upload(setup, kind):
    c, clipboard = setup
    c.client.download.return_value = payload(kind)
    c.auto_sync_tick()
    c.pool.complete()
    assert c.last_sig == clipboard.value.signature()
    c._clipboard_changed()
    c._upload_captured = Mock()
    c.auto_tick()
    assert not c._upload_captured.called


def test_delayed_notification_preserves_pending(setup, monkeypatch):
    c, clipboard = setup
    monkeypatch.setattr(appmod.cb, "capture", lambda **kwargs: None)
    c.auto_sync_tick()
    c.pool.complete()
    assert c._sync_capture_pending is not None
    c._clipboard_changed()
    assert c._sync_capture_pending is not None
    c._upload_captured = Mock()
    c.auto_tick()
    assert not c._upload_captured.called


def test_upload_capture_keeps_size_limit(setup, monkeypatch):
    c, _ = setup
    capture = Mock(return_value=None)
    monkeypatch.setattr(appmod.cb, "capture", capture)
    c.auto_tick()
    capture.assert_called_once_with(max_file_bytes=1000)


def test_failure_retry_and_unknown_kind(setup):
    c, _ = setup
    c.client.list_items_for_sync.side_effect = [ApiError("offline"), [meta("one")]]
    c.auto_sync_tick()
    c.pool.complete()
    assert c._sync_token is None
    c.client.download.return_value = payload(99)
    c.auto_sync_tick()
    c.pool.complete(1)
    assert not appmod.cb.set_clipboard.called
    assert c._sync_anchor is None


def test_ordering_and_missing_anchor(setup):
    c, _ = setup
    c.auto_sync_tick()
    c.pool.complete()
    c.client.list_items_for_sync.return_value = [meta("older", 99)]
    c.auto_sync_tick()
    c.pool.complete(1)
    c.client.list_items_for_sync.return_value = [meta("same", 100), meta("one", 100)]
    c.auto_sync_tick()
    c.pool.complete(2)
    assert c._sync_anchor == "same"
    c.client.list_items_for_sync.return_value = [meta("unknown", 100)]
    c.auto_sync_tick()
    c.pool.complete(3)
    assert c._sync_anchor == "same"
    assert "无法确定同秒" in c._sync_error


def test_old_server_warning_and_recovery(setup):
    c, _ = setup
    c.client.list_items_for_sync.side_effect = [ApiError("missing", status=404), []]
    c.auto_sync_tick()
    c.pool.complete()
    assert "升级服务端" in c._sync_error
    c.auto_sync_tick()
    c.pool.complete(1)
    assert c._sync_error is None
    c.set_phase.assert_called_with("就绪")


def test_history_refresh_is_independent_and_single_flight(setup):
    c, _ = setup
    c.settings.auto_history_sync = True
    c.settings.history_limit = 50
    c.client.list_items.return_value = [meta("history")]
    c.client.previews.return_value = {}
    c.client.me.return_value = {"quota": {}}
    c._on_refreshed = Mock()
    c.auto_refresh_history()
    c.auto_refresh_history()
    assert len(c.pool.jobs) == 1
    c.pool.complete()
    c._on_refreshed.assert_called_once()
    c.client.list_items.assert_called_once_with(limit=50)
    assert not appmod.cb.set_clipboard.called


def test_history_disable_and_manual_refresh(setup):
    c, _ = setup
    c.settings.auto_history_sync = True
    c.settings.history_limit = 50
    c.client.list_items.return_value = []
    c.client.previews.return_value = {}
    c.client.me.return_value = {}
    c._on_refreshed = Mock()
    c.auto_refresh_history()
    c.settings.auto_history_sync = False
    c._history_epoch = 1
    c.pool.complete()
    assert not c._on_refreshed.called
    c.auto_refresh_history()
    assert len(c.pool.jobs) == 1
    c.refresh()
    c.pool.complete(1)
    c._on_refreshed.assert_called_once()


def test_auto_refresh_does_not_supersede_manual_request(setup):
    c, _ = setup
    c.settings.auto_history_sync = True
    c.settings.history_limit = 50
    c.client.list_items.return_value = []
    c.client.previews.return_value = {}
    c.client.me.return_value = {}
    c._on_refreshed = Mock()
    c.refresh()
    c.auto_refresh_history()
    assert len(c.pool.jobs) == 1
    c.pool.complete()
    c._on_refreshed.assert_called_once()
    c.auto_refresh_history()
    assert len(c.pool.jobs) == 2


def test_dev_settings_safe_defaults(monkeypatch):
    from clipsync_win.config import Settings
    monkeypatch.setattr(sys, "_clipsync_dev", True, raising=False)
    settings = Settings()
    assert not settings.auto_upload and not settings.auto_sync and not settings.hotkey
    assert not settings.auto_history_sync
    monkeypatch.setattr(sys, "_clipsync_dev", False)
    assert Settings().hotkey == "Ctrl+Alt+V"
    assert Settings().auto_history_sync


def test_legacy_file_image_preview(setup, monkeypatch):
    c, _ = setup
    c._preview_request = 0
    c._preview_previous_status = None
    c._ensure = lambda: True
    overlay = SimpleNamespace(show_image=Mock(), show_text=Mock(), close_overlay=Mock())
    c.window = SimpleNamespace(overlay=overlay, lbl_phase=SimpleNamespace(text=lambda: "就绪"),
                               set_status=Mock(), isVisible=lambda: True)
    image = Mock()
    image.loadFromData.return_value = True
    image.isNull.return_value = False
    monkeypatch.setattr(appmod, "QPixmap", lambda: image)
    c.client.download.return_value = SimpleNamespace(kind=framing.KIND_FILE, name="old.png",
                                                      mime="image/png", body=b"image")
    c.preview_item("old", framing.KIND_FILE)
    c.pool.complete()
    overlay.show_image.assert_called_once_with(image)
    overlay.show_text.assert_not_called()


def test_sync_interval_settings_roundtrip_and_bad_values(monkeypatch, tmp_path):
    import json
    from clipsync_win.config import Settings

    monkeypatch.setattr(Settings, "apply_paths", lambda self: None)
    path = tmp_path / "config.json"
    path.write_text('{}', encoding='utf-8')
    settings = Settings.load(str(path))
    assert (settings.history_sync_interval_seconds, settings.auto_sync_interval_seconds) == (5, 5)
    for bad, expected in [(None, 5), ('oops', 5), (True, 5), (0, 1), (999999, 3600), ('12', 12)]:
        path.write_text(json.dumps({'history_sync_interval_seconds': bad, 'auto_sync_interval_seconds': bad}), encoding='utf-8')
        loaded = Settings.load(str(path))
        assert (loaded.history_sync_interval_seconds, loaded.auto_sync_interval_seconds) == (expected, expected)
    settings.history_sync_interval_seconds, settings.auto_sync_interval_seconds = 17, 23
    settings.save(str(path))
    loaded = Settings.load(str(path))
    assert (loaded.history_sync_interval_seconds, loaded.auto_sync_interval_seconds) == (17, 23)


def test_sync_settings_dialog_and_running_timers(monkeypatch, tmp_path):
    from PyQt6.QtCore import QTimer
    from PyQt6.QtWidgets import QApplication, QDialog, QGroupBox
    from clipsync_win import registry
    from clipsync_win.config import Profile, Settings
    from clipsync_win.ui import SettingsDialog

    monkeypatch.setattr(registry, 'is_autostart_enabled', lambda: False)
    monkeypatch.setattr(Settings, 'apply_paths', lambda self: None)
    app = QApplication.instance() or QApplication([])
    settings = Settings(profiles=[Profile()], auto_sync=True, auto_history_sync=True)
    controller = Mock(settings=settings, settings_path=str(tmp_path / 'config.json'))
    controller.client = None
    controller._profile_sig.return_value = 'same'
    controller.change_storage_root.return_value = False
    controller.apply_settings.return_value = 'off'
    dlg = SettingsDialog(None, settings, controller)
    group = dlg.cb_history_sync.parentWidget()
    assert isinstance(group, QGroupBox) and group.title() == '服务器同步'
    assert dlg.cb_auto_sync.parentWidget() is group
    assert (dlg.sp_history_interval.value(), dlg.sp_sync_interval.value()) == (5, 5)
    dlg.sp_history_interval.setValue(17)
    dlg.sp_sync_interval.setValue(23)
    dlg.accept()
    assert dlg.result() == QDialog.DialogCode.Accepted
    assert (settings.history_sync_interval_seconds, settings.auto_sync_interval_seconds) == (17, 23)
    loaded = Settings.load(controller.settings_path)
    assert (loaded.history_sync_interval_seconds, loaded.auto_sync_interval_seconds) == (17, 23)
    controller.apply_settings.assert_called_once()
    dlg.close()

    c = appmod.Controller.__new__(appmod.Controller)
    QObject.__init__(c)
    c.settings = settings
    c.sync_timer, c.history_timer, c.clip_timer = QTimer(c), QTimer(c), QTimer(c)
    c.sync_timer.start(5000)
    c.history_timer.start(5000)
    c._sync_enabled = c._history_enabled = True
    c._sync_epoch = c._history_epoch = 0
    c.window, c.tray_builder = Mock(), Mock()
    c.client = None
    c.profile = lambda: settings.current()
    c._mask_state = settings.mask_text_preview
    c._sync_latency_timer = Mock()
    c._hotkey_suspended = True
    c._set_autostart = Mock(return_value='off')
    c.apply_settings()
    assert c.sync_timer.isActive() and c.sync_timer.interval() == 23000
    assert c.history_timer.isActive() and c.history_timer.interval() == 17000
    assert c.clip_timer.interval() == settings.auto_debounce_ms
    settings.auto_sync = settings.auto_history_sync = False
    c.apply_settings()
    assert not c.sync_timer.isActive() and not c.history_timer.isActive()
    assert app is not None


def test_sync_page_scroll_and_unfocused_save(monkeypatch, tmp_path):
    from PyQt6.QtCore import Qt
    from PyQt6.QtTest import QTest
    from PyQt6.QtWidgets import QApplication, QDialogButtonBox, QLabel
    from clipsync_win import registry
    from clipsync_win.config import Profile, Settings
    from clipsync_win.ui import SettingsDialog

    from clipsync_win.theme import Theme
    monkeypatch.setattr(registry, 'is_autostart_enabled', lambda: False)
    app = QApplication.instance() or QApplication([])
    previous_style = app.styleSheet()
    app.setStyleSheet(Theme.stylesheet())
    settings = Settings(profiles=[Profile()], auto_history_sync=False)
    controller = Mock(settings=settings, settings_path=str(tmp_path / 'config.json'))
    controller.client = None
    controller._profile_sig.return_value = 'same'
    controller.change_storage_root.return_value = False
    controller.apply_settings.return_value = 'off'
    dlg = SettingsDialog(None, settings, controller)
    dlg.show()
    dlg.tabs.setCurrentIndex(1)
    app.processEvents()
    scroll = dlg.tabs.widget(1)
    labels = {label.text(): label for label in scroll.findChildren(QLabel)}
    history_label = labels['历史同步间隔（秒）']
    sync_label = labels['最新内容接收间隔（秒）']
    original_width = sync_label.fontMetrics().horizontalAdvance(sync_label.text())
    for style in (Theme.stylesheet(), Theme.stylesheet() + '\nQLabel { font-size: 24px; }'):
        app.setStyleSheet(style)
        app.processEvents()
        for label in (history_label, sync_label):
            assert label.width() >= label.fontMetrics().horizontalAdvance(label.text())
        assert dlg.sp_history_interval.x() == dlg.sp_sync_interval.x()
    assert sync_label.fontMetrics().horizontalAdvance(sync_label.text()) > original_width
    app.setStyleSheet(Theme.stylesheet())
    app.processEvents()
    controls = [dlg.cb_history_sync, history_label, dlg.sp_history_interval,
                dlg.cb_auto_sync, sync_label, dlg.sp_sync_interval]
    for size in (None, (480, 240)):
        if size:
            dlg.setFixedSize(*size)
            app.processEvents()
        for control in controls:
            scroll.ensureWidgetVisible(control, 50, 50)
            app.processEvents()
            pos = control.mapTo(scroll.viewport(), control.rect().topLeft())
            assert scroll.viewport().rect().contains(pos)
            assert scroll.viewport().rect().contains(pos + control.rect().bottomRight())
    dlg.sp_history_interval.setFocus()
    dlg.sp_history_interval.lineEdit().selectAll()
    QTest.keyClicks(dlg.sp_history_interval.lineEdit(), '37')
    dlg.sp_sync_interval.setFocus()
    dlg.sp_sync_interval.lineEdit().selectAll()
    QTest.keyClicks(dlg.sp_sync_interval.lineEdit(), '41')
    assert dlg.sp_sync_interval.hasFocus() or dlg.sp_sync_interval.lineEdit().hasFocus()
    save = dlg.findChild(QDialogButtonBox).button(QDialogButtonBox.StandardButton.Save)
    QTest.mouseClick(save, Qt.MouseButton.LeftButton)
    assert (settings.history_sync_interval_seconds, settings.auto_sync_interval_seconds) == (37, 41)
    app.setStyleSheet(previous_style)


def test_reenable_waits_for_old_request(setup):
    c, _ = setup
    c.auto_sync_tick()
    c._sync_enabled = False
    c._sync_epoch += 1
    c._sync_enabled = True
    c._sync_epoch += 1
    c.auto_sync_tick()
    assert len(c.pool.jobs) == 1
    c.pool.complete()
    assert not appmod.cb.set_clipboard.called
    c.auto_sync_tick()
    c.pool.complete(1)
    assert appmod.cb.set_clipboard.call_count == 1
