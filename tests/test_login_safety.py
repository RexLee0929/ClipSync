import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'client'), str(ROOT / 'client' / 'windows')]

from PyQt6.QtWidgets import QApplication
from clipsync_core.client import ClipSyncClient
from clipsync_win.app import Controller, CredentialSavedError
from clipsync_win.config import Profile, Settings
from clipsync_win.ui import LoginDialog, RegisterDialog, SettingsDialog


class LoginSafetyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication([])

    def test_open_login_invalidates_pending_reconnect_even_on_cancel(self):
        controller = SimpleNamespace(_auth_generation=4, _auth_recovery=4, profile=lambda: Profile(), window=mock.Mock(),
                                     registration_settings_snapshot=mock.Mock())
        controller._invalidate_auth_recovery = lambda: Controller._invalidate_auth_recovery(controller)
        with mock.patch('clipsync_win.app.LoginDialog') as factory:
            factory.return_value.exec.return_value = False
            Controller.open_login(controller)
        self.assertEqual(controller._auth_generation, 5)
        self.assertIsNone(controller._auth_recovery)
        self.assertFalse(controller._login_in_progress)

    def test_main_login_identity_change_clears_upload_signature(self):
        from clipsync_core.framing import KIND_TEXT
        from clipsync_win.clipboard import Captured
        for url, username, changed in [('https://b.test', 'alice', True),
                                       ('https://a.test', 'bob', True),
                                       ('https://a.test', 'alice', False)]:
            with self.subTest(url=url, username=username):
                profile = Profile(url='https://a.test', username='alice')
                cap = Captured(KIND_TEXT, b'same clipboard')
                values = {'url': url, 'username': username, 'password': 'password',
                          'cafile': '', 'pins': [], 'allow_insecure_http': False}
                dlg = SimpleNamespace(exec=lambda: True, registered_client=None, values=lambda: values)
                c = SimpleNamespace(profile=lambda: profile, window=mock.Mock(),
                    registration_settings_snapshot=mock.Mock(), _auth_generation=0,
                    last_sig=cap.signature(), _sync_capture_pending=5,
                    save_settings=mock.Mock(), _run_auth=mock.Mock())
                c._invalidate_auth_recovery = lambda: Controller._invalidate_auth_recovery(c)
                c._apply_profile_values = lambda p, v: Controller._apply_profile_values(c, p, v)
                with mock.patch('clipsync_win.app.LoginDialog', return_value=dlg):
                    Controller.open_login(c)
                self.assertEqual(c.last_sig, '' if changed else cap.signature())
                self.assertEqual(c._sync_capture_pending, None if changed else 5)
                c.client = mock.Mock()
                c.busy = False
                if not changed:
                    c._sync_capture_pending = None
                c.settings = SimpleNamespace(auto_upload=True, auto_max_bytes=1000,
                    auto_upload_text=True, auto_upload_image=True, auto_upload_file=True)
                c._upload_captured = mock.Mock()
                with mock.patch('clipsync_win.app.cb.capture', return_value=cap):
                    Controller.auto_tick(c)
                self.assertEqual(c._upload_captured.called, changed)

    def test_profile_name_editor_new_edit_cancel_and_save(self):
        for operation, entered, expected in (
                ('_add', '  工作服务器  ', '工作服务器'),
                ('_add', ' ', 'new.test'),
                ('_edit', '默认服务器', '默认服务器'),
                ('_edit', 'a.test', 'a.test'),
                ('_edit', '', 'new.test')):
            with self.subTest(operation=operation, entered=entered), tempfile.TemporaryDirectory() as tmp:
                settings = Settings(profiles=[Profile(name='a.test', url='https://a.test', username='alice')])
                path = str(Path(tmp) / 'config.json')
                settings.save(path)
                controller = mock.Mock()
                controller.settings = settings
                controller.settings_path = path
                controller.client = None
                controller._profile_sig = Controller._profile_sig
                controller.apply_settings.return_value = None
                controller.change_storage_root.return_value = False
                dlg = SettingsDialog(None, settings, controller)
                dlg.list_profiles.setCurrentRow(0)

                def fill(form):
                    self.assertTrue(form.config_mode)
                    self.assertEqual(form.ed_name.text(), '' if operation == '_add' else 'a.test')
                    form.ed_name.setText(entered)
                    form.ed_url.setText('https://new.test')
                    form.ed_user.setText('alice')
                    form.accept()
                    return form.result()

                with mock.patch.object(LoginDialog, 'exec', fill):
                    getattr(dlg, operation)()
                idx = 1 if operation == '_add' else 0
                self.assertEqual(dlg.settings.profiles[idx].name, expected)
                self.assertIn(expected, dlg.list_profiles.item(idx).text())
                self.assertEqual(Settings.load(path).profiles[0].name, 'a.test')
                with mock.patch('clipsync_win.registry.is_autostart_enabled', return_value=False):
                    dlg.accept()
                self.assertEqual(Settings.load(path).profiles[idx].name, expected)
                dlg.close()

        settings = Settings(profiles=[Profile(name='原名称', url='https://a.test', username='alice')])
        controller = mock.Mock(settings=settings, client=None)
        dlg = SettingsDialog(None, settings, controller)
        dlg.list_profiles.setCurrentRow(0)
        def change_then_accept(form):
            form.ed_name.setText('仅草稿')
            form.accept()
            return form.result()
        with mock.patch.object(LoginDialog, 'exec', change_then_accept):
            dlg._edit()
        dlg.reject()
        self.assertEqual(settings.profiles[0].name, '原名称')

    def test_name_only_change_does_not_rebind(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = Settings(profiles=[Profile(name='旧名称', url='https://a.test', username='alice')])
            controller = mock.Mock(settings=settings, settings_path=str(Path(tmp) / 'config.json'), client=None)
            controller._profile_sig = Controller._profile_sig
            controller.change_storage_root.return_value = False
            dlg = SettingsDialog(None, settings, controller)
            dlg.settings.profiles[0].name = '新名称'
            with mock.patch('clipsync_win.registry.is_autostart_enabled', return_value=False):
                dlg.accept()
            controller._rebind_client.assert_not_called()
            self.assertEqual(Settings.load(controller.settings_path).profiles[0].name, '新名称')

    def test_name_flows_through_login_registration_and_application(self):
        controller = SimpleNamespace(settings=SimpleNamespace(device_id='d'), _auth_generation=1,
                                     pool=mock.Mock(), revoke_temporary_client=mock.Mock())
        dlg = LoginDialog(None, Profile(name='旧名称', url='https://a.test', username='alice'),
                          'test', controller, lambda: b'{}', config_mode=True)
        dlg.ed_name.setText(' 我的服务器 ')
        dlg.ed_pass.setText('password')
        with mock.patch('clipsync_win.ui.dialog.confirm', return_value=True):
            dlg._login_now()
        controller.pool.submit.call_args.kwargs['on_done'](mock.Mock())
        self.assertEqual(dlg.login_values['name'], '我的服务器')
        self.assertNotIn('password', dlg.login_values)
        dlg.close()

        for name in (' 我的服务器 ', ''):
            reg = RegisterDialog(None, Profile(), controller, {'name': name, 'url': 'https://a.test'})
            reg.ed_user.setText('alice')
            reg.ed_pass.setText('password123')
            reg.ed_pass2.setText('password123')
            reg._submit()
            controller.pool.submit.call_args.kwargs['on_done'](mock.Mock())
            self.assertEqual(reg.registered['name'], name)
            p = Profile(name='默认服务器')
            Controller._apply_profile_values(None, p, reg.registered)
            self.assertEqual(p.name, '我的服务器' if name else 'a.test')
            reg.close()

        p = Profile(name='自定义', url='https://a.test', username='alice')
        values = {'url': 'https://b.test', 'username': 'alice', 'cafile': '', 'pins': [],
                  'allow_insecure_http': False}
        Controller._apply_profile_values(None, p, values)
        self.assertEqual(p.name, '自定义')
        p.name = '默认服务器'
        Controller._apply_profile_values(None, p, values)
        self.assertEqual(p.name, '默认服务器')

    def test_login_queries_server_info_before_login(self):
        controller = SimpleNamespace(settings=SimpleNamespace(device_id='d'), _auth_generation=1,
                                     pool=mock.Mock(), revoke_temporary_client=mock.Mock())
        dlg = LoginDialog(None, Profile(), 'test', controller, lambda: b'{}', config_mode=True)
        dlg.ed_url.setText('https://example.test')
        dlg.ed_user.setText('alice')
        dlg.ed_pass.setText('password')
        client = mock.Mock()
        with mock.patch('clipsync_win.ui.dialog.confirm', return_value=True), mock.patch('clipsync_core.client.ClipSyncClient', return_value=client):
            dlg._login_now()
            work = controller.pool.submit.call_args.args[0]
            self.assertIs(work(), client)
        self.assertEqual([c[0] for c in client.method_calls], ['server_info', 'login'])
        dlg.close()

    def test_submit_failure_restores_dialog(self):
        controller = SimpleNamespace(settings=SimpleNamespace(device_id='d'), _auth_generation=1,
                                     pool=mock.Mock(), revoke_temporary_client=mock.Mock())
        controller.pool.submit.side_effect = RuntimeError('failed')
        dlg = LoginDialog(None, Profile(), 'test', controller, lambda: b'{}', config_mode=True)
        dlg.ed_url.setText('https://example.test')
        dlg.ed_user.setText('alice')
        dlg.ed_pass.setText('password')
        with mock.patch('clipsync_win.ui.dialog.confirm', return_value=True), mock.patch('clipsync_win.ui.dialog.error'):
            dlg._login_now()
        self.assertFalse(dlg._running)
        self.assertTrue(dlg.isEnabled())
        self.assertEqual(dlg.ed_pass.text(), '')
        dlg.close()

    def test_stale_or_uncommitted_session_revoked_but_saved_session_not_revoked(self):
        for generation, failure, should_revoke in [(1, ValueError('failed'), True), (0, None, True), (1, CredentialSavedError('saved'), False)]:
            with self.subTest(generation=generation, failure=failure):
                controller = mock.Mock()
                controller._auth_generation = 1
                controller.save_registered_profile.side_effect = failure
                client = mock.Mock()
                dlg = SimpleNamespace(login_generation=generation, login_values={}, login_client=client, login_snapshot=b'{}')
                settings_dlg = SimpleNamespace(controller=controller)
                with mock.patch('clipsync_win.ui.dialog.error'):
                    SettingsDialog._save_login_result(settings_dlg, None, dlg)
                self.assertEqual(controller.revoke_temporary_client.called, should_revoke)

    def test_stale_login_callback_revokes_session(self):
        profile = Profile(url='https://example.test', username='alice')
        client = mock.Mock()
        controller = SimpleNamespace(window=mock.Mock(), client=None, _client_sig=None,
                                     _auth_generation=0, _latency_busy=False,
                                     profile=lambda: profile, _profile_sig=lambda p: p.key(),
                                     build_client=lambda: client, pool=mock.Mock(),
                                     revoke_temporary_client=mock.Mock(), _on_ready=mock.Mock(),
                                     _on_auth_error=mock.Mock())
        Controller._run_auth(controller, lambda c: None)
        callback = controller.pool.submit.call_args.kwargs['on_done']
        controller._auth_generation += 1
        callback(client)
        controller.revoke_temporary_client.assert_called_once_with(client)
        controller._on_ready.assert_not_called()

    def test_login_finishing_during_shutdown_saves_credentials_without_refresh(self):
        profile = Profile(url='https://example.test', username='alice')
        client = SimpleNamespace(state=SimpleNamespace(username='alice'))
        c = SimpleNamespace(window=mock.Mock(), client=None, _client_sig=None, _quitting=False,
            _auth_generation=0, _latency_busy=False, profile=lambda: profile,
            _profile_sig=lambda p: p.key(), build_client=lambda: client, pool=mock.Mock(),
            creds=mock.Mock(), log=mock.Mock(), revoke_temporary_client=mock.Mock(),
            _on_ready=mock.Mock(), _on_auth_error=mock.Mock())
        Controller._run_auth(c, lambda client: None)
        callback = c.pool.submit.call_args.kwargs['on_done']
        c._quitting = True
        with mock.patch('clipsync_win.app.state_to_dict', return_value={'token': 'saved'}):
            callback(client)
        c.creds.put.assert_called_once_with(profile.key(), {'token': 'saved'})
        c._on_ready.assert_not_called()
        c.revoke_temporary_client.assert_not_called()

    def test_failed_login_revokes_only_new_token_and_preserves_original_error(self):
        for token, logout_fails in [('new-token', False), ('new-token', True), (None, False), ('old-token', False)]:
            with self.subTest(token=token, logout_fails=logout_fails):
                client = ClipSyncClient('https://example.test', timeout=30)
                old = SimpleNamespace(token='old-token')
                client.state = old
                client.fetch_kdf_params = mock.Mock(return_value={'salt': 'AA', 'iterations': 1})
                response = {'wrapped_dek': 'AA'}
                if token is not None:
                    response['token'] = token
                client._request = mock.Mock(return_value=response)
                client.session.request = mock.Mock(side_effect=RuntimeError('logout failed') if logout_fails else None)
                original = ValueError('unwrap failed')
                with mock.patch('clipsync_core.client.crypto.derive_keys', return_value=(b'a', b'b')), \
                     mock.patch('clipsync_core.client.crypto.unwrap_dek', side_effect=original):
                    with self.assertRaises(ValueError) as caught:
                        client.login('alice', 'password')
                self.assertIs(caught.exception, original)
                self.assertIs(client.state, old)
                if token == 'new-token':
                    call = client.session.request.call_args
                    self.assertEqual(call.args, ('POST', client._url('/auth/logout')))
                    self.assertEqual(call.kwargs['headers']['Authorization'], 'Bearer new-token')
                    self.assertEqual(call.kwargs['timeout'], 5.0)
                    self.assertFalse(call.kwargs['allow_redirects'])
                else:
                    client.session.request.assert_not_called()

    def test_invalid_login_response_after_unwrap_revokes_token(self):
        client = ClipSyncClient('https://example.test', timeout=2)
        client.fetch_kdf_params = mock.Mock(return_value={'salt': 'AA', 'iterations': 1})
        client._request = mock.Mock(return_value={'token': 'new-token', 'wrapped_dek': 'AA'})
        client.session.request = mock.Mock()
        with mock.patch('clipsync_core.client.crypto.derive_keys', return_value=(b'a', b'b')), \
             mock.patch('clipsync_core.client.crypto.unwrap_dek', return_value=b'dek'):
            with self.assertRaises(KeyError):
                client.login('alice', 'password')
        self.assertIsNone(client.state)
        self.assertEqual(client.session.request.call_args.kwargs['headers']['Authorization'], 'Bearer new-token')
        self.assertEqual(client.session.request.call_args.kwargs['timeout'], 2)

    def test_login_callback_reports_failure_and_preserves_saved_token(self):
        for failure, revoke in [(OSError('credentials failed'), True), (CredentialSavedError('saved'), False)]:
            with self.subTest(failure=failure):
                profile = Profile(url='https://example.test', username='alice')
                client = mock.Mock()
                controller = SimpleNamespace(window=mock.Mock(), client=None, _client_sig=None,
                    _auth_generation=0, _latency_busy=False, profile=lambda: profile,
                    _profile_sig=lambda p: p.key(), build_client=lambda: client, pool=mock.Mock(),
                    revoke_temporary_client=mock.Mock(), _on_ready=mock.Mock(side_effect=failure),
                    _on_auth_error=mock.Mock())
                Controller._run_auth(controller, lambda c: None)
                controller.pool.submit.call_args.kwargs['on_done'](client)
                controller._on_auth_error.assert_called_once_with(failure)
                self.assertEqual(controller.revoke_temporary_client.called, revoke)

    def test_callback_with_real_ready_preserves_saved_credentials(self):
        for fail_at in ('credentials', 'settings', 'window'):
            with self.subTest(fail_at=fail_at):
                profile = Profile(url='https://example.test', username='alice')
                client = SimpleNamespace(state=SimpleNamespace(username='alice'))
                controller = SimpleNamespace(window=mock.Mock(), client=None, _client_sig=None,
                    _auth_generation=0, _latency_busy=False, profile=lambda: profile,
                    _profile_sig=lambda p: p.key(), build_client=lambda: client, pool=mock.Mock(),
                    creds=mock.Mock(), save_settings=mock.Mock(), revoke_temporary_client=mock.Mock(),
                    _on_auth_error=mock.Mock())
                controller._on_ready = lambda c: Controller._on_ready(controller, c)
                if fail_at == 'credentials':
                    controller.creds.put.side_effect = OSError('credentials failed')
                elif fail_at == 'settings':
                    controller.save_settings.side_effect = OSError('settings failed')
                else:
                    controller.window.set_connection.side_effect = OSError('window failed')
                with mock.patch('clipsync_win.app.state_to_dict', return_value={'token': 'new-token'}):
                    Controller._run_auth(controller, lambda c: None)
                    controller.pool.submit.call_args.kwargs['on_done'](client)
                self.assertEqual(controller.revoke_temporary_client.called, fail_at == 'credentials')
                self.assertEqual(controller._on_auth_error.call_count, 1)
                error = controller._on_auth_error.call_args.args[0]
                self.assertEqual(isinstance(error, CredentialSavedError), fail_at != 'credentials')
                controller.creds.put.assert_called_once()

    def test_bootstrap_ready_failures_report_without_revoking_saved_session(self):
        for fail_at in ('credentials', 'settings'):
            with self.subTest(fail_at=fail_at):
                profile = Profile(url='https://example.test', username='alice')
                state = SimpleNamespace(base_url=profile.url, username='alice', device_id='device')
                client = SimpleNamespace(state=state, server_info=mock.Mock(), resume=mock.Mock())
                creds = mock.Mock()
                creds.get.return_value = {'token': 'saved-token'}
                controller = SimpleNamespace(_quitting=False, _auth_generation=0, _auth_recovery=None,
                    _latency_busy=False, profile=lambda: profile, _profile_sig=lambda p: p.key(),
                    creds=creds, build_client=lambda: client, pool=mock.Mock(), window=mock.Mock(),
                    save_settings=mock.Mock(), revoke_temporary_client=mock.Mock(), _on_auth_error=mock.Mock())
                controller._on_ready = lambda c, resumed=False: Controller._on_ready(controller, c, resumed=resumed)
                if fail_at == 'credentials':
                    creds.put.side_effect = OSError('credentials failed')
                else:
                    controller.save_settings.side_effect = OSError('settings failed')
                with mock.patch('clipsync_win.app.dict_to_state', return_value=state), \
                     mock.patch('clipsync_win.app.state_to_dict', return_value={'token': 'saved-token'}):
                    Controller.bootstrap(controller)
                    submit = controller.pool.submit.call_args
                    result = submit.args[0]()
                    submit.kwargs['on_done'](result)
                client.resume.assert_called_once_with(state)
                controller.revoke_temporary_client.assert_not_called()
                controller._on_auth_error.assert_called_once()
                error = controller._on_auth_error.call_args.args[0]
                self.assertEqual(isinstance(error, CredentialSavedError), fail_at == 'settings')
                self.assertIsNone(controller._auth_recovery)

    def test_ready_classifies_credential_and_settings_failures(self):
        for fail_at in ('credentials', 'settings'):
            with self.subTest(fail_at=fail_at):
                profile = Profile(url='https://example.test', username='alice')
                controller = SimpleNamespace(profile=lambda: profile, creds=mock.Mock(),
                    _profile_sig=lambda p: p.key(), save_settings=mock.Mock(), window=mock.Mock())
                client = SimpleNamespace(state=mock.Mock(username='alice'))
                if fail_at == 'credentials':
                    controller.creds.put.side_effect = OSError('credentials failed')
                else:
                    controller.save_settings.side_effect = OSError('settings failed')
                with mock.patch('clipsync_win.app.state_to_dict', return_value={}):
                    with self.assertRaises(CredentialSavedError if fail_at == 'settings' else OSError):
                        Controller._on_ready(controller, client)


if __name__ == '__main__':
    unittest.main()
