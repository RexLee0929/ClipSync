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
