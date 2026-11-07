import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "client"))
sys.path.insert(0, str(ROOT / "client" / "windows"))

from clipsync_win import paths, registry, version


def test_dev_isolation_ignores_release_paths(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "_clipsync_dev", True, raising=False)
    monkeypatch.setattr(paths, "_local_base", lambda: str(tmp_path))
    monkeypatch.setattr(paths, "_config_cache", "")
    monkeypatch.setattr(paths, "_data_root_override", "")
    monkeypatch.setenv("CLIPSYNC_CONFIG_DIR", str(tmp_path / "release-config"))
    monkeypatch.setenv("CLIPSYNC_DATA_DIR", str(tmp_path / "release-data"))
    monkeypatch.setenv("CLIPSYNC_REGISTRY_SANDBOX", str(tmp_path / "release-registry"))
    assert paths.config_dir() == str(tmp_path / "ClipSync-Dev" / "config")
    assert paths.data_root() == str(tmp_path / "ClipSync-Dev" / "data")
    paths.set_data_root(str(tmp_path / "release-data"))
    assert paths.data_root() == str(tmp_path / "ClipSync-Dev" / "data")
    assert registry._sandbox_path() == os.path.join(paths.config_dir(), "registry.json")
    assert paths.migrate_legacy() == []
    assert version.version_string() == f"{version.VERSION_MAJOR}.{version.VERSION_MINOR}.{version.VERSION_PATCH} Dev"


def test_dev_storage_switch_has_no_side_effects(monkeypatch, tmp_path):
    from clipsync_win.app import Controller

    monkeypatch.setattr(sys, "_clipsync_dev", True, raising=False)
    messages = []
    class Stub:
        def notify(self, *args, **kwargs):
            messages.append(args)
    target = tmp_path / "release"
    assert Controller.change_storage_root(Stub(), str(target)) is False
    assert not target.exists()
    assert messages


def test_dev_autostart_disabled(monkeypatch):
    monkeypatch.setattr(sys, "_clipsync_dev", True, raising=False)
    assert not registry.is_autostart_enabled()
    assert not registry.set_autostart(True)
    assert registry.sync_autostart(True) == "failed"
    assert registry.sync_autostart(False) == "off"


def test_dev_never_registers_hotkey(monkeypatch):
    from clipsync_win.hotkey import HotkeyManager
    monkeypatch.setattr(sys, "_clipsync_dev", True, raising=False)
    manager = HotkeyManager()
    manager.enabled = True
    assert not manager.install(None, 0, ["Ctrl+Alt+V"], lambda: None)
    assert "开发版" in manager.error
    assert not manager._registered


def test_dev_aumid_is_distinct(monkeypatch):
    import importlib
    monkeypatch.setattr(sys, "_clipsync_dev", True, raising=False)
    try:
        importlib.reload(version)
        assert version.AUMID == "ClipSync.Desktop.Dev.1"
    finally:
        monkeypatch.delattr(sys, "_clipsync_dev")
        importlib.reload(version)
    assert version.AUMID == "ClipSync.Desktop.1"


def test_dev_upload_cancel_preserves_setting(monkeypatch):
    from types import SimpleNamespace
    from clipsync_win.app import Controller, dialog
    monkeypatch.setattr(sys, "_clipsync_dev", True, raising=False)
    monkeypatch.setattr(dialog, "confirm", lambda *args: False)
    states = []
    stub = SimpleNamespace(settings=SimpleNamespace(auto_upload=False, thumbnails=True, minimize_to_tray=True),
                           window=SimpleNamespace(sync_checks=lambda *args: states.append(args)))
    Controller.set_auto_upload(stub, True)
    assert stub.settings.auto_upload is False
    assert states == [(False, True, True)]


def test_dev_settings_sync_confirmation(monkeypatch, tmp_path):
    from unittest.mock import Mock
    from PyQt6.QtWidgets import QApplication, QDialog
    from clipsync_win.config import Profile, Settings
    from clipsync_win.ui import SettingsDialog, dialog

    monkeypatch.setattr(sys, '_clipsync_dev', True, raising=False)
    monkeypatch.setattr(registry, 'is_autostart_enabled', lambda: False)
    app = QApplication.instance() or QApplication([])
    for field in ('auto_upload', 'auto_sync'):
        for approved in (False, True):
            settings = Settings(profiles=[Profile()], auto_upload=False, auto_sync=False)
            controller = Mock(settings=settings, settings_path=str(tmp_path / f'{field}-{approved}.json'))
            controller.client = None
            controller._profile_sig.return_value = 'same'
            controller.apply_settings.return_value = 'off'
            controller.change_storage_root.return_value = False
            confirm = Mock(return_value=approved)
            monkeypatch.setattr(dialog, 'confirm', confirm)
            dlg = SettingsDialog(None, settings, controller)
            (dlg.cb_auto if field == 'auto_upload' else dlg.cb_auto_sync).setChecked(True)
            dlg.accept()
            confirm.assert_called_once()
            assert '剪贴板' in confirm.call_args.args[2]
            assert '服务器' in confirm.call_args.args[2]
            assert getattr(settings, field) is approved
            assert (dlg.result() == QDialog.DialogCode.Accepted) is approved
            assert (tmp_path / f'{field}-{approved}.json').exists() is approved
            dlg.close()
    assert app is not None


def test_dev_menu_and_tray_upload_confirmation(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock
    from clipsync_win.app import Controller, dialog

    monkeypatch.setattr(sys, '_clipsync_dev', True, raising=False)
    for entry in ('menu', 'tray'):
        for approved in (False, True):
            settings = SimpleNamespace(auto_upload=False, thumbnails=True, minimize_to_tray=True)
            stub = SimpleNamespace(settings=settings, window=Mock(), save_settings=Mock(),
                                   apply_settings=Mock(), flash=Mock())
            stub.set_auto_upload = lambda on: Controller.set_auto_upload(stub, on)
            confirm = Mock(return_value=approved)
            monkeypatch.setattr(dialog, 'confirm', confirm)
            if entry == 'menu':
                Controller.on_menu_check(stub, 'auto', True)
            else:
                Controller.toggle_auto_upload(stub, True)
            confirm.assert_called_once()
            assert '剪贴板' in confirm.call_args.args[2]
            assert '服务器' in confirm.call_args.args[2]
            assert settings.auto_upload is approved
            assert stub.save_settings.called is approved
            assert stub.apply_settings.called is approved
            if not approved:
                stub.window.sync_checks.assert_called_once_with(False, True, True)


def test_dev_hook_is_build_only():
    spec = (ROOT / "client" / "windows" / "clipsync.spec").read_text(encoding="utf-8")
    assert 'if dev_build else []' in spec
    hook = (ROOT / "client" / "windows" / "dev_runtime_hook.py").read_text(encoding="utf-8")
    assert 'sys._clipsync_dev = True' in hook
