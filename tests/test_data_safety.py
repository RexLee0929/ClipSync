import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'client'), str(ROOT / 'client' / 'windows')]
from clipsync_win.config import Settings
from clipsync_win import paths
from clipsync_core.vault import Vault


class DataSafetyTests(unittest.TestCase):
    def test_vault_key_initialization_failures_retry_and_reload(self):
        for failure in ('protect', 'write', 'publish'):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as d:
                p = Path(d) / 'vault.json'
                vault = Vault(str(p))
                data = {'version': 1, 'profiles': {'account': {'token': 'secret'}}}
                with mock.patch('clipsync_core.vault._IS_WIN', True), mock.patch('clipsync_core.vault.dpapi_protect', side_effect=lambda b: b), mock.patch('clipsync_core.vault.dpapi_unprotect', side_effect=lambda b: b):
                    fdopen = os.fdopen
                    def failing_writer(fd, mode):
                        real = fdopen(fd, mode)
                        wrapper = mock.MagicMock()
                        wrapper.__enter__.return_value = wrapper
                        wrapper.__exit__.side_effect = lambda *args: real.close()
                        wrapper.write.side_effect = OSError('write failure')
                        return wrapper
                    publication = 'rename' if os.name == 'nt' else 'link'
                    target = {'protect': 'clipsync_core.vault.dpapi_protect', 'write': 'clipsync_core.vault.os.fdopen', 'publish': 'clipsync_core.vault.os.' + publication}[failure]
                    effect = failing_writer if failure == 'write' else OSError('failure')
                    with mock.patch(target, side_effect=effect):
                        with self.assertRaises(OSError):
                            vault.save(data)
                    self.assertIsNone(vault._key)
                    self.assertFalse(p.exists())
                    self.assertFalse(Path(vault.key_path).exists())
                    self.assertEqual(list(Path(d).iterdir()), [])
                    vault.save(data)
                    self.assertEqual(Vault(str(p)).load(), data)

    def test_vault_existing_without_key_is_preserved(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 'vault.json'
            p.write_bytes(b'existing')
            vault = Vault(str(p))
            with mock.patch('clipsync_core.vault._IS_WIN', True), mock.patch('clipsync_core.vault.dpapi_protect') as protect:
                with self.assertRaisesRegex(ValueError, '密钥丢失'):
                    vault.save({'profiles': {}})
            protect.assert_not_called()
            self.assertIsNone(vault._key)
            self.assertEqual(p.read_bytes(), b'existing')
            self.assertFalse(Path(vault.key_path).exists())

    def test_vault_plaintext_migration_and_invalid_files(self):
        import json
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 'vault.json'
            legacy = {'version': 1, 'profiles': [{'base_url': 'https://example.test', 'username': 'alice', 'token': 'secret'}]}
            p.write_text(json.dumps(legacy), encoding='utf-8')
            vault = Vault(str(p))
            with mock.patch('clipsync_core.vault._IS_WIN', True), mock.patch('clipsync_core.vault.dpapi_protect', side_effect=lambda b: b), mock.patch('clipsync_core.vault.dpapi_unprotect', side_effect=lambda b: b):
                data = vault.load()
                vault.save(data)
                self.assertEqual(Vault(str(p)).load(), data)
                self.assertTrue(json.loads(p.read_text(encoding='utf-8'))['encrypted'])
        for original in ('{bad', '{"encrypted":true,"blob":"bad"}', '{"encrypted":true}', '{"encrypted":1,"profiles":{}}', '{"blob":"ciphertext","profiles":{}}', '{"profiles":[{}]}', '{"version":2,"profiles":{}}'):
            with self.subTest(original=original), tempfile.TemporaryDirectory() as d:
                p = Path(d) / 'vault.json'
                p.write_text(original, encoding='utf-8')
                vault = Vault(str(p))
                with mock.patch('clipsync_core.vault._IS_WIN', True), mock.patch('clipsync_core.vault.dpapi_protect') as protect:
                    with self.assertRaises(ValueError):
                        vault.save({'profiles': {}})
                protect.assert_not_called()
                self.assertEqual(p.read_text(encoding='utf-8'), original)
                self.assertFalse(Path(vault.key_path).exists())
                self.assertIsNone(vault._key)

    def test_credential_store_plaintext_migration_without_hardlinks(self):
        import json
        from clipsync_win.config import CredentialStore
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 'vault.json'
            legacy = {'version': 1, 'profiles': {'old': {'token': 'old-secret'}}}
            p.write_text(json.dumps(legacy), encoding='utf-8')
            with mock.patch('clipsync_core.vault._IS_WIN', True), mock.patch('clipsync_core.vault.dpapi_protect', side_effect=lambda b: b), mock.patch('clipsync_core.vault.dpapi_unprotect', side_effect=lambda b: b):
                store = CredentialStore(str(p))
                self.assertEqual(store.get('old'), {'token': 'old-secret'})
                if os.name == 'nt':
                    with mock.patch('clipsync_core.vault.os.link', side_effect=OSError('硬链接不可用')):
                        store.put('new', {'token': 'new-secret'})
                else:
                    store.put('new', {'token': 'new-secret'})
                reloaded = CredentialStore(str(p))
                self.assertEqual(reloaded.get('old'), {'token': 'old-secret'})
                self.assertEqual(reloaded.get('new'), {'token': 'new-secret'})
                self.assertTrue(json.loads(p.read_text(encoding='utf-8'))['encrypted'])

    def test_vault_concurrent_key_is_used_and_corrupt_key_preserved(self):
        for existing in (b'k' * 32, b'corrupt'):
            with self.subTest(existing=existing), tempfile.TemporaryDirectory() as d:
                p = Path(d) / 'vault.json'
                vault = Vault(str(p))
                data = {'version': 1, 'profiles': {'account': {'token': 'secret'}}}
                publication = 'rename' if os.name == 'nt' else 'link'
                publish = getattr(os, publication)
                def race(src, dst):
                    Path(dst).write_bytes(existing)
                    return publish(src, dst)
                with mock.patch('clipsync_core.vault._IS_WIN', True), mock.patch('clipsync_core.vault.dpapi_protect', side_effect=lambda b: b), mock.patch('clipsync_core.vault.dpapi_unprotect', side_effect=lambda b: b), mock.patch('clipsync_core.vault.os.' + publication, side_effect=race):
                    if len(existing) != 32:
                        with self.assertRaisesRegex(ValueError, '密钥无效'):
                            vault.save(data)
                        self.assertIsNone(vault._key)
                        self.assertFalse(p.exists())
                    else:
                        vault.save(data)
                        self.assertEqual(vault._key, existing)
                        self.assertEqual(Vault(str(p)).load(), data)
                self.assertEqual(Path(vault.key_path).read_bytes(), existing)
                self.assertFalse(list(Path(d).glob('.vault-key-*')))

    def test_invalid_settings_are_preserved(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 'config.json'
            p.write_text('{bad', encoding='utf-8')
            with self.assertRaises(ValueError):
                Settings.load(str(p))
            self.assertEqual(p.read_text(encoding='utf-8'), '{bad')

    def test_invalid_vault_is_preserved(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 'vault.json'
            p.write_text('{bad', encoding='utf-8')
            with self.assertRaises(ValueError):
                Vault(str(p)).load()
            self.assertEqual(p.read_text(encoding='utf-8'), '{bad')

    def test_failed_atomic_replace_preserves_vault(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 'vault.json'
            p.write_text('original', encoding='utf-8')
            with mock.patch('clipsync_core.vault._IS_WIN', False), mock.patch('clipsync_core.vault.os.replace', side_effect=OSError('failure')):
                with self.assertRaises(OSError):
                    Vault(str(p)).save({'profiles': {}})
            self.assertEqual(p.read_text(encoding='utf-8'), 'original')
            self.assertEqual([x.name for x in Path(d).iterdir()], ['vault.json'])

    def test_invalid_profiles_and_duplicate_vault_keys_are_preserved(self):
        with tempfile.TemporaryDirectory() as d:
            config = Path(d) / 'config.json'
            config.write_text('{"profiles":[1]}', encoding='utf-8')
            with self.assertRaises(ValueError):
                Settings.load(str(config))
            vault = Path(d) / 'vault.json'
            original = '{"profiles":[{"key":"x"},{"key":"x"}]}'
            vault.write_text(original, encoding='utf-8')
            with self.assertRaises(ValueError):
                Vault(str(vault)).load()
            self.assertEqual(vault.read_text(encoding='utf-8'), original)

    def test_legacy_partial_target_rejected_without_mixing(self):
        with tempfile.TemporaryDirectory() as d:
            old, target = Path(d) / 'old' / paths.APP_NAME, Path(d) / 'target'
            old.mkdir(parents=True); target.mkdir()
            (old / 'vault.json').write_text('old vault')
            (old / 'vault.json.key').write_text('old key')
            (target / 'vault.json').write_text('new vault')
            config = target / 'config.json'
            config.write_text('{}')
            with mock.patch.object(paths, '_IS_WIN', True), mock.patch.dict(os.environ, {'CLIPSYNC_CONFIG_DIR': '', 'CLIPSYNC_DATA_DIR': ''}), mock.patch.object(paths, '_local_base', return_value=str(old.parent)), mock.patch.object(paths, 'data_root', return_value=str(target)), mock.patch.object(paths, 'settings_file', return_value=str(config)):
                with self.assertRaisesRegex(ValueError, '旧凭据迁移目标不完整'):
                    paths.migrate_legacy()
            self.assertEqual((target / 'vault.json').read_text(), 'new vault')
            self.assertFalse((target / 'vault.json.key').exists())

    def test_vault_legacy_unidentifiable_and_invalid_values_preserved(self):
        import json
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 'vault.json'
            for profiles in ([{}], [{'base_url': 'https://x'}], {'https://x|alice': 'invalid'}, [None]):
                original = json.dumps({'profiles': profiles})
                p.write_text(original, encoding='utf-8')
                with self.assertRaises(ValueError):
                    Vault(str(p)).load()
                self.assertEqual(p.read_text(encoding='utf-8'), original)
            valid = {'profiles': [{'base_url': 'https://x', 'username': 'alice', 'token': 't'}, {'key': 'legacy', 'token': 'other'}]}
            p.write_text(json.dumps(valid), encoding='utf-8')
            result = Vault(str(p)).load()
            self.assertEqual(result['profiles']['https://x|alice']['token'], 't')
            self.assertEqual(result['profiles']['legacy']['token'], 'other')

    def test_legacy_config_copy_failure_leaves_no_target_and_retries(self):
        import shutil
        with tempfile.TemporaryDirectory() as d:
            install, target = Path(d) / 'install', Path(d) / 'dest' / 'config.json'
            (install / 'config').mkdir(parents=True)
            old = install / 'config' / 'settings.json'
            old.write_text('{"profiles":[]}')
            target.parent.mkdir()
            def failed(src, dst):
                Path(dst).write_text('partial')
                raise OSError('copy failed')
            with mock.patch.object(paths, '_IS_WIN', True), mock.patch.dict(os.environ, {'CLIPSYNC_CONFIG_DIR': '', 'CLIPSYNC_DATA_DIR': ''}), mock.patch.object(paths, 'install_dir', return_value=str(install)), mock.patch.object(paths, 'settings_file', return_value=str(target)):
                with mock.patch.object(shutil, 'copy2', side_effect=failed):
                    with self.assertRaises(OSError):
                        paths.migrate_legacy(config_only=True)
                self.assertFalse(target.exists())
                self.assertEqual(list(target.parent.iterdir()), [])
                self.assertEqual(old.read_text(), '{"profiles":[]}')
                paths.migrate_legacy(config_only=True)
                self.assertEqual(target.read_text(), old.read_text())

    def test_legacy_migration_no_hardlink_and_target_race(self):
        import shutil
        with tempfile.TemporaryDirectory() as d:
            install, target = Path(d) / 'install', Path(d) / 'dest' / 'config.json'
            (install / 'config').mkdir(parents=True)
            old = install / 'config' / 'settings.json'
            old.write_text('legacy')
            target.parent.mkdir()
            with mock.patch.object(paths, '_IS_WIN', True), mock.patch.dict(os.environ, {'CLIPSYNC_CONFIG_DIR': '', 'CLIPSYNC_DATA_DIR': ''}), mock.patch.object(paths, 'install_dir', return_value=str(install)), mock.patch.object(paths, 'settings_file', return_value=str(target)), mock.patch.object(os, 'link', side_effect=OSError('no hard links')):
                paths.migrate_legacy(config_only=True)
                self.assertEqual(target.read_text(), 'legacy')
                target.unlink()
                original_copy = shutil.copy2
                def racing_copy(src, dst):
                    result = original_copy(src, dst)
                    target.write_text('concurrent')
                    return result
                with mock.patch.object(shutil, 'copy2', side_effect=racing_copy):
                    with self.assertRaises(OSError):
                        paths.migrate_legacy(config_only=True)
                self.assertEqual(target.read_text(), 'concurrent')
                self.assertEqual(old.read_text(), 'legacy')
                self.assertEqual([p.name for p in target.parent.iterdir()], ['config.json'])

    def test_bad_profile_field_is_not_overwritten(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 'config.json'
            content = '{"profiles":[{"pins":123}]}'
            p.write_text(content, encoding='utf-8')
            with self.assertRaises(ValueError):
                Settings.load(str(p))
            self.assertEqual(p.read_text(encoding='utf-8'), content)

    def test_credential_save_failure_keeps_memory(self):
        from clipsync_win.config import CredentialStore
        with tempfile.TemporaryDirectory() as d:
            store = CredentialStore(str(Path(d) / 'vault.json'))
            with mock.patch.object(store.vault, 'save', side_effect=OSError('failure')):
                with self.assertRaises(OSError):
                    store.put('key', {'token': 'new'})
            self.assertIsNone(store.get('key'))

    def test_second_copy_failure_can_retry(self):
        import shutil
        with tempfile.TemporaryDirectory() as d:
            src, dst = Path(d) / 'src', Path(d) / 'dst'
            src.mkdir(); dst.mkdir()
            names = ['vault.json', 'vault.json.key']
            for name in names:
                (src / name).write_text(name)
            original = shutil.copy2
            def copy(s, target):
                if str(s).endswith('.key'):
                    raise OSError('second copy failed')
                return original(s, target)
            with mock.patch('clipsync_win.paths.shutil.copy2', side_effect=copy):
                with self.assertRaises(OSError):
                    paths.move_dir_contents(str(src), str(dst), names)
            self.assertEqual(list(dst.iterdir()), [])
            self.assertTrue(all((src / n).read_text() == n for n in names))
            self.assertEqual(paths.move_dir_contents(str(src), str(dst), names), names)

    def test_vault_copy_concurrent_target_is_never_overwritten(self):
        import shutil
        with tempfile.TemporaryDirectory() as d:
            src, dst = Path(d) / 'src', Path(d) / 'dst'
            src.mkdir(); dst.mkdir()
            (src / 'vault.json').write_text('source')
            (src / 'vault.json.key').write_text('key')
            original_copy = shutil.copy2
            def race(s, temporary):
                result = original_copy(s, temporary)
                if str(s).endswith('.key'):
                    (dst / 'vault.json.key').write_text('concurrent')
                return result
            with mock.patch.object(shutil, 'copy2', side_effect=race):
                with self.assertRaises(OSError):
                    paths.move_dir_contents(str(src), str(dst), ['vault.json', 'vault.json.key'])
            self.assertEqual((dst / 'vault.json.key').read_text(), 'concurrent')
            self.assertFalse((dst / 'vault.json').exists())
            self.assertEqual((src / 'vault.json').read_text(), 'source')
            self.assertEqual((src / 'vault.json.key').read_text(), 'key')
            self.assertEqual([x.name for x in dst.iterdir()], ['vault.json.key'])

    def test_copy_conflict_preserves_source(self):
        with tempfile.TemporaryDirectory() as d:
            src, dst = Path(d) / 'src', Path(d) / 'dst'
            src.mkdir(); dst.mkdir()
            (src / 'vault.json').write_text('source')
            (dst / 'vault.json').write_text('target')
            with self.assertRaises(FileExistsError):
                paths.move_dir_contents(str(src), str(dst), ['vault.json'])
            self.assertEqual((src / 'vault.json').read_text(), 'source')
            self.assertEqual((dst / 'vault.json').read_text(), 'target')

    def test_copy_failure_cleans_partial_and_preserves_source(self):
        with tempfile.TemporaryDirectory() as d:
            src, dst = Path(d) / 'src', Path(d) / 'dst'
            src.mkdir(); dst.mkdir()
            (src / 'vault.json').write_text('source')
            with mock.patch('clipsync_win.paths.shutil.copy2', side_effect=OSError('failure')):
                with self.assertRaises(OSError):
                    paths.move_dir_contents(str(src), str(dst), ['vault.json'])
            self.assertTrue((src / 'vault.json').exists())
            self.assertFalse((dst / 'vault.json').exists())


class SaveSelectedTests(unittest.TestCase):
    def make_controller(self, payload):
        from types import SimpleNamespace
        client = mock.Mock()
        client.download.return_value = payload
        window = mock.Mock()
        window.selected_id.return_value = 'item'
        window.selected_ids.return_value = ['item']
        window._selection_generation = 0
        window.previews = {}
        return SimpleNamespace(client=client, window=window, pool=mock.Mock(),
                               _auth_generation=1, _quitting=False, _ensure=lambda: True,
                               _handle_error=mock.Mock(), flash=mock.Mock())

    def test_suggested_names_and_save_without_preview(self):
        from clipsync_core.framing import Payload, KIND_TEXT, KIND_IMAGE, KIND_FILE
        from clipsync_win.app import Controller
        cases = [
            (Payload(KIND_TEXT, '', 'text/plain', b'text'), 'clipboard.txt'),
            (Payload(KIND_IMAGE, '', 'image/jpeg', b'jpeg'), 'clipboard.jpg'),
            (Payload(KIND_IMAGE, '', 'image/png', b'png'), 'clipboard.png'),
            (Payload(KIND_FILE, 'folder/报告.pdf', 'application/pdf', b'file'), '报告.pdf'),
            (Payload(KIND_IMAGE, '', 'image/gif', b'gif'), 'clipboard.gif'),
            (Payload(KIND_IMAGE, '', 'image/webp', b'webp'), 'clipboard.webp'),
            (Payload(KIND_IMAGE, '', 'image/heic', b'heic'), 'clipboard.heic'),
            (Payload(KIND_IMAGE, '', 'image/heif', b'heif'), 'clipboard.heif'),
            (Payload(KIND_FILE, '', 'application/unknown', b'bin'), 'clipboard.bin'),
            (Payload(KIND_FILE, '../bad:name.txt', '', b'data'), 'bad_name.txt'),
            (Payload(KIND_FILE, 'CON.txt', '', b'data'), 'clipboard.bin'),
        ]
        with tempfile.TemporaryDirectory() as d:
            for payload, expected in cases:
                with self.subTest(expected=expected):
                    c = self.make_controller(payload)
                    path = str(Path(d) / 'output')
                    with mock.patch('clipsync_win.app.QFileDialog.getSaveFileName', return_value=(path, '')) as dialog:
                        Controller.save_selected(c)
                        dialog.assert_not_called()
                        call = c.pool.submit.call_args
                        result = call.args[0]()
                        call.kwargs['on_done'](result)
                        dialog.assert_called_once_with(c.window, '另存为', expected)
                    c.client.download.assert_called_once_with('item')
                    self.assertEqual(Path(path).read_bytes(), payload.body)

    def test_cancel_failure_and_stale_requests_never_write(self):
        from clipsync_core.framing import Payload, KIND_TEXT
        from clipsync_win.app import Controller
        payload = Payload(KIND_TEXT, '', 'text/plain', b'new')
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'existing.txt'
            path.write_bytes(b'original')
            for mode in ('cancel', 'selection', 'selection_returned', 'client', 'generation', 'quit', 'dialog_change', 'failure', 'new_request'):
                with self.subTest(mode=mode):
                    c = self.make_controller(payload)
                    with mock.patch('clipsync_win.app.QFileDialog.getSaveFileName') as dialog:
                        Controller.save_selected(c)
                        call = c.pool.submit.call_args
                        if mode == 'cancel':
                            dialog.return_value = ('', '')
                        elif mode == 'dialog_change':
                            def change(*args):
                                c.window._selection_generation += 1
                                return str(path), ''
                            dialog.side_effect = change
                        else:
                            dialog.return_value = (str(path), '')
                        if mode == 'selection':
                            c.window.selected_id.return_value = 'other'
                            c.window._selection_generation += 1
                        elif mode == 'selection_returned':
                            c.window._selection_generation += 2
                        elif mode == 'client':
                            c.client = mock.Mock()
                        elif mode == 'generation':
                            c._auth_generation += 1
                        elif mode == 'quit':
                            c._quitting = True
                        elif mode == 'new_request':
                            Controller.save_selected(c)
                        if mode == 'failure':
                            call.kwargs['on_error'](ValueError('failed'))
                            c._handle_error.assert_called_once()
                        else:
                            call.kwargs['on_done'](call.args[0]())
                        if mode not in ('cancel', 'dialog_change'):
                            dialog.assert_not_called()
                        self.assertEqual(path.read_bytes(), b'original')
                        c.flash.assert_not_called()


class ControllerSafetyTests(unittest.TestCase):
    def test_first_start_empty_profiles_registration(self):
        import json
        from types import SimpleNamespace
        from clipsync_win.app import Controller
        from clipsync_win.config import Profile
        for disk_profiles in (None, []):
            for index in (None, 0):
                with self.subTest(disk_profiles=disk_profiles, index=index), tempfile.TemporaryDirectory() as d:
                    path = Path(d) / 'config.json'
                    data = {'auto_upload': False}
                    if disk_profiles is not None:
                        data['profiles'] = disk_profiles
                    path.write_text(json.dumps(data), encoding='utf-8')
                    settings = Settings(profiles=[Profile()])
                    c = SimpleNamespace(settings=settings, settings_path=str(path), creds=mock.Mock(),
                                        _auth_generation=0, _latency_busy=False, last_sig='',
                                        window=mock.Mock(), cancel_preview=mock.Mock(), _on_ready=mock.Mock(),
                                        _apply_profile_values=lambda p, v: Controller._apply_profile_values(c, p, v))
                    c.registration_settings_snapshot = lambda: Controller.registration_settings_snapshot(c)
                    values = {'url': 'https://b.test', 'username': 'bob', 'cafile': '', 'pins': [],
                              'allow_insecure_http': False, 'use_system_proxy': False}
                    state = SimpleNamespace(base_url=values['url'], username='bob')
                    client = SimpleNamespace(base_url=values['url'], state=state, cafile=None, pins=[],
                                             allow_insecure_http=False, session=SimpleNamespace(trust_env=False))
                    snapshot = c.registration_settings_snapshot()
                    with mock.patch('clipsync_win.app.state_to_dict', return_value={'token': 'test'}):
                        result = Controller.save_registered_profile(c, index, values, client, snapshot)
                    saved = json.loads(path.read_text(encoding='utf-8'))
                    self.assertEqual(saved['profiles'][result]['url'], values['url'])
                    self.assertEqual(len(saved['profiles']), 2 if index is None else 1)
                    self.assertEqual(settings.profiles[result].username, 'bob')
                    self.assertEqual(saved['auto_upload'], False)
                    reloaded = Settings.load(str(path))
                    self.assertEqual(reloaded.profiles[result].url, values['url'])
                    self.assertEqual(reloaded.profiles[result].username, 'bob')
                    self.assertEqual(reloaded.active, 0)

    def test_registration_snapshot_accepts_legacy_profile_defaults(self):
        import json
        from types import SimpleNamespace
        from clipsync_win.app import Controller
        from clipsync_win.config import Profile
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'config.json'
            path.write_text(json.dumps({'profiles': [{'url': 'https://a.test', 'username': 'alice'}]}), encoding='utf-8')
            c = SimpleNamespace(settings=Settings(profiles=[Profile(url='https://a.test', username='alice')]),
                                settings_path=str(path))
            self.assertEqual(Controller.registration_settings_snapshot(c), path.read_bytes())

    def test_main_registration_reports_persistence_failures(self):
        from types import SimpleNamespace
        from clipsync_win.app import Controller
        from clipsync_win.config import Profile
        for message in ('账号已注册，但登录凭据保存失败，请稍后手动登录。',
                        '账号已注册，登录凭据已保存，但服务器配置未保存或已发生变化，请重新添加该服务器。'):
            with self.subTest(message=message):
                profile = Profile(url='https://a.test', username='alice')
                client = object()
                dlg = SimpleNamespace(exec=lambda: True, registered_client=client,
                                      registered_values={'url': 'https://b.test'}, registration_snapshot=b'snapshot')
                c = SimpleNamespace(profile=lambda: profile, settings=SimpleNamespace(active=0), _auth_generation=0,
                                    window=mock.Mock(), registration_settings_snapshot=mock.Mock(),
                                    save_registered_profile=mock.Mock(side_effect=OSError(message)), flash=mock.Mock())
                c._invalidate_auth_recovery = lambda: Controller._invalidate_auth_recovery(c)
                with mock.patch('clipsync_win.app.LoginDialog', return_value=dlg), \
                     mock.patch('clipsync_win.app.dialog.error') as error:
                    Controller.open_login(c)
                c.save_registered_profile.assert_called_once_with(0, dlg.registered_values, client, b'snapshot')
                self.assertIn('账号已注册', error.call_args.args[1])
                self.assertIn(message, error.call_args.args[2])
                self.assertIn('请勿重复注册', error.call_args.args[2])
                self.assertEqual(profile.url, 'https://a.test')
                c.flash.assert_not_called()

    def test_registration_snapshot_conflict_and_unrelated_settings(self):
        import json
        from types import SimpleNamespace
        from clipsync_win.app import Controller
        from clipsync_win.config import Profile
        with tempfile.TemporaryDirectory() as d:
            path = str(Path(d) / 'config.json')
            settings = Settings(profiles=[Profile(url='https://a.test', username='alice')])
            settings.save(path)
            c = SimpleNamespace(settings=settings, settings_path=path, creds=mock.Mock(),
                                _apply_profile_values=lambda p, v: Controller._apply_profile_values(c, p, v))
            c.registration_settings_snapshot = lambda: Controller.registration_settings_snapshot(c)
            snapshot = c.registration_settings_snapshot()
            settings.auto_upload = True
            values = {'url': 'https://b.test', 'username': 'bob', 'cafile': '', 'pins': [],
                      'allow_insecure_http': False, 'use_system_proxy': False}
            state = SimpleNamespace(base_url=values['url'], username='bob')
            client = SimpleNamespace(base_url=values['url'], state=state, cafile=None, pins=[],
                                     allow_insecure_http=False, session=SimpleNamespace(trust_env=False))
            with mock.patch('clipsync_win.app.state_to_dict', return_value={'token': 'test'}):
                Controller.save_registered_profile(c, None, values, client, snapshot)
            with open(path, encoding='utf-8') as f:
                saved = json.load(f)
            self.assertFalse(saved['auto_upload'])
            self.assertEqual(len(saved['profiles']), 2)
            settings.profiles[0].username = 'changed'
            with self.assertRaises(ValueError):
                c.registration_settings_snapshot()
            settings.profiles[0].username = 'alice'
            snapshot = c.registration_settings_snapshot()
            with open(path, 'a', encoding='utf-8') as f:
                f.write(' ')
            with self.assertRaisesRegex(ValueError, '账号已注册'):
                Controller.save_registered_profile(c, 1, values, client, snapshot)

    def test_registered_profile_isolation_and_persistence(self):
        from types import SimpleNamespace
        from clipsync_win.app import Controller
        from clipsync_win.config import Profile

        values = {'name': '自定义名称', 'url': 'https://b.test', 'username': 'bob', 'cafile': '', 'pins': [],
                  'allow_insecure_http': False, 'use_system_proxy': False}
        for mode, login in ((mode, login) for mode in ('new', 'inactive', 'active', 'mismatch', 'duplicate',
                                                       'vault_failure', 'config_failure', 'stale')
                            for login in (False, True)):
            with self.subTest(mode=mode, login=login), tempfile.TemporaryDirectory() as d:
                a = Profile(name='A', url='https://a.test', username='alice')
                b = Profile(name='B', url='https://old.test', username='old')
                settings = Settings(profiles=[a, b], active=0)
                state = SimpleNamespace(base_url='https://b.test', username='bob')
                client = SimpleNamespace(base_url='https://b.test', state=state, cafile=None, pins=[],
                                         allow_insecure_http=False, session=SimpleNamespace(trust_env=False))
                old_client = object()
                c = SimpleNamespace(settings=settings, settings_path=str(Path(d) / 'config.json'),
                                    creds=mock.Mock(), client=old_client, _auth_generation=4,
                                    _latency_busy=True, last_sig='old', window=mock.Mock(),
                                    cancel_preview=mock.Mock(), _on_ready=mock.Mock(),
                                    _apply_profile_values=lambda p, v: Controller._apply_profile_values(c, p, v))
                index = None if mode == 'new' else 0 if mode == 'active' else 1
                if mode == 'mismatch':
                    state.username = 'someone-else'
                if mode == 'duplicate':
                    settings.profiles.append(Profile(url=values['url'], username=values['username']))
                if mode == 'vault_failure':
                    c.creds.put.side_effect = OSError('vault failure')
                settings.save(c.settings_path)
                c.registration_settings_snapshot = lambda: Controller.registration_settings_snapshot(c)
                snapshot = c.registration_settings_snapshot()
                if mode == 'stale':
                    with open(c.settings_path, 'a', encoding='utf-8') as f:
                        f.write(' ')
                with mock.patch('clipsync_win.app.state_to_dict', return_value={'token': 'secret'}), \
                     mock.patch('clipsync_win.app.os.replace', side_effect=OSError('config failure') if mode == 'config_failure' else os.replace) as save:
                    if mode in ('mismatch', 'duplicate', 'vault_failure', 'config_failure', 'stale'):
                        with self.assertRaises((ValueError, OSError)) as raised:
                            Controller.save_registered_profile(c, index, values, client, snapshot, login=login)
                        self.assertIn('登录成功' if login else '账号已注册', str(raised.exception))
                        self.assertIs(settings.profiles[0], a)
                        self.assertIs(settings.profiles[1], b)
                        self.assertIs(c.client, old_client)
                        c._on_ready.assert_not_called()
                        self.assertEqual(c._auth_generation, 4)
                        if mode in ('mismatch', 'duplicate', 'stale'):
                            c.creds.put.assert_not_called()
                            save.assert_not_called()
                        if mode == 'vault_failure':
                            save.assert_not_called()
                        if mode == 'config_failure':
                            c.creds.put.assert_called_once_with('https://b.test|bob', {'token': 'secret'})
                            save.assert_called_once()
                        continue
                    result = Controller.save_registered_profile(c, index, values, client, snapshot, login=login)
                    self.assertEqual(settings.profiles[result].key(), 'https://b.test|bob')
                    self.assertEqual(settings.profiles[result].name, '自定义名称')
                    self.assertEqual(Settings.load(c.settings_path).profiles[result].name, '自定义名称')
                    c.creds.put.assert_called_once_with('https://b.test|bob', {'token': 'secret'})
                    save.assert_called_once()
                    self.assertEqual(settings.active, 0)
                    if mode == 'active':
                        self.assertEqual(c._auth_generation, 5)
                        c._on_ready.assert_called_once_with(client, persisted=True)
                        c.cancel_preview.assert_called_once()
                        c.window.overlay.close_overlay.assert_called_once()
                        c.window.set_rows.assert_called_once_with([], {})
                        c.window.set_latency.assert_called_once_with(None)
                    else:
                        self.assertEqual(c._auth_generation, 4)
                        self.assertIs(c.client, old_client)
                        c._on_ready.assert_not_called()

    def test_stale_profile_test_finishes_without_persisting_old_result(self):
        from types import SimpleNamespace
        from clipsync_win.app import Controller
        from clipsync_win.config import Profile

        for change, outcome in (('generation', 'done'), ('profile', 'error')):
            with self.subTest(change=change, outcome=outcome):
                profile = Profile(name='test', url='https://example.test')
                c = SimpleNamespace(_auth_generation=1, _profile_sig=Controller._profile_sig,
                                    settings=SimpleNamespace(device_id='test-device'),
                                    pool=mock.Mock(), save_settings=mock.Mock())
                callback = mock.Mock()
                Controller.test_profile(c, profile, callback)
                handlers = c.pool.submit.call_args.kwargs
                if change == 'generation':
                    c._auth_generation += 1
                else:
                    profile.url = 'https://changed.test'
                if outcome == 'done':
                    handlers['on_done']((SimpleNamespace(version='old'), 1))
                else:
                    handlers['on_error']('old error')
                callback.assert_called_once_with(None)
                c.save_settings.assert_not_called()
                self.assertNotEqual(profile.server_version, 'old')

    def test_failed_upload_can_retry_and_binds_client(self):
        from types import SimpleNamespace
        from clipsync_win.app import Controller
        from clipsync_win.clipboard import Captured
        from clipsync_core.framing import KIND_TEXT
        c = SimpleNamespace(busy=False, last_sig='', client=mock.Mock(), _auth_generation=1, _clipboard_revision=0,
                            settings=SimpleNamespace(default_ttl=60, thumbnails=False),
                            window=mock.Mock(), pool=mock.Mock(), _handle_error=mock.Mock(),
                            flash=mock.Mock(), refresh=mock.Mock())
        cap = Captured(KIND_TEXT, b'example')
        original = c.client
        Controller._upload_captured(c, cap, manual=False)
        work = c.pool.submit.call_args.args[0]
        failed = c.pool.submit.call_args.kwargs['on_error']
        c.client = mock.Mock()
        work()
        original.upload_text.assert_called_once()
        failed('failed')
        self.assertEqual(c.last_sig, '')
        self.assertFalse(c.busy)
        c._handle_error.assert_not_called()

    def test_same_client_upload_failure_then_success(self):
        from types import SimpleNamespace
        from clipsync_win.app import Controller
        from clipsync_win.clipboard import Captured
        from clipsync_core.framing import KIND_TEXT
        c = SimpleNamespace(busy=False, last_sig='', client=mock.Mock(), _auth_generation=1, _clipboard_revision=0,
                            settings=SimpleNamespace(default_ttl=60, thumbnails=False), window=mock.Mock(),
                            pool=mock.Mock(), _handle_error=mock.Mock(), flash=mock.Mock(), refresh=mock.Mock())
        cap = Captured(KIND_TEXT, b'retry')
        c.client.upload_text.side_effect = [OSError('offline'), {'id': 'ok'}]
        Controller._upload_captured(c, cap, False)
        first = c.pool.submit.call_args
        with self.assertRaises(OSError):
            first.args[0]()
        first.kwargs['on_error']('offline')
        self.assertEqual(c.last_sig, '')
        Controller._upload_captured(c, cap, False)
        second = c.pool.submit.call_args
        second.kwargs['on_done'](second.args[0]())
        self.assertEqual(c.last_sig, cap.signature())
        self.assertEqual(c.client.upload_text.call_count, 2)

    def test_flash_repeated_text_keeps_error_color_until_latest_timer(self):
        from types import SimpleNamespace
        from clipsync_win.app import Controller
        label = mock.Mock()
        state = {'text': 'error', 'role': 'error'}
        label.text.side_effect = lambda: state['text']
        label.property.side_effect = lambda name: state['role']
        window = mock.Mock(lbl_phase=label)
        window.isVisible.return_value = True
        window.set_phase.side_effect = lambda text, error=False: state.update(text=text, role='error' if error else '')
        c = SimpleNamespace(window=window, log=mock.Mock(), silent=False)
        timers = []
        with mock.patch('clipsync_win.app.QTimer.singleShot', side_effect=lambda ms, fn: timers.append(fn)):
            Controller.flash(c, 'done')
            Controller.flash(c, 'done')
        timers[0]()
        self.assertEqual(state['text'], 'done')
        timers[1]()
        self.assertEqual(state, {'text': 'error', 'role': 'error'})

    def test_flash_different_messages_restore_original_error(self):
        from types import SimpleNamespace
        from clipsync_win.app import Controller
        state = {'text': '原错误', 'role': 'error'}
        label = mock.Mock()
        label.text.side_effect = lambda: state['text']
        label.property.side_effect = lambda name: state['role']
        window = mock.Mock(lbl_phase=label)
        window.isVisible.return_value = True
        window.set_phase.side_effect = lambda text, error=False: state.update(text=text, role='error' if error else '')
        c = SimpleNamespace(window=window, log=mock.Mock(), silent=False)
        timers = []
        with mock.patch('clipsync_win.app.QTimer.singleShot', side_effect=lambda ms, fn: timers.append(fn)):
            Controller.flash(c, 'A')
            Controller.flash(c, 'B')
        timers[0]()
        self.assertEqual(state['text'], 'B')
        timers[1]()
        self.assertEqual(state, {'text': '原错误', 'role': 'error'})

    def test_download_same_filename_preserves_previous_reference(self):
        from clipsync_win import clipboard
        from clipsync_core.framing import KIND_FILE
        with tempfile.TemporaryDirectory() as d:
            board = mock.Mock()
            with mock.patch.object(paths, 'temp_dir', return_value=d), mock.patch.object(clipboard.QApplication, 'clipboard', return_value=board):
                self.assertTrue(clipboard.set_clipboard(KIND_FILE, b'first', '../folder/report.txt'))
                first = Path(board.setMimeData.call_args.args[0].urls()[0].toLocalFile())
                self.assertTrue(clipboard.set_clipboard(KIND_FILE, b'second', '../folder/report.txt'))
                second = Path(board.setMimeData.call_args.args[0].urls()[0].toLocalFile())
                self.assertNotEqual(first, second)
                self.assertEqual(first.read_bytes(), b'first')
                self.assertEqual(second.read_bytes(), b'second')
                self.assertEqual(first.name, 'report.txt')
                clipboard.set_clipboard(KIND_FILE, b'safe', '../CON')
                reserved = Path(board.setMimeData.call_args.args[0].urls()[0].toLocalFile())
                self.assertEqual(reserved.name, 'download.bin')
                self.assertTrue(reserved.is_relative_to(Path(d)))

    def test_early_startup_failure_logged_and_gui_modes(self):
        from clipsync_win import app
        with tempfile.TemporaryDirectory() as d:
            original = Path(d) / 'original'
            original.write_text('preserve')
            error_log = Path(d) / 'error.log'
            with mock.patch.object(app.paths, 'migrate_legacy', side_effect=OSError('migration failed')), mock.patch.object(app.paths, 'error_log_file', return_value=str(error_log)), mock.patch.object(app.paths, 'default_data_root', return_value=d), mock.patch.object(app, 'emit') as emit, mock.patch.object(app, 'QApplication') as qt, mock.patch.object(app, 'SingleInstanceGuard') as guard, mock.patch.object(app.dialog, 'error') as dialog:
                qt.instance.return_value = None
                self.assertEqual(app.main([]), 1)
                dialog.assert_called_once()
                self.assertEqual(dialog.call_args.kwargs['log_path'], str(error_log))
                self.assertIn('migration failed', error_log.read_text(encoding='utf-8'))
                self.assertEqual(original.read_text(), 'preserve')
                dialog.reset_mock(); qt.reset_mock()
                self.assertEqual(app.main(['--silent']), 1)
                dialog.assert_not_called(); qt.assert_called_once()
                self.assertEqual(guard.return_value.release.call_count, 2)
                qt.reset_mock()
                self.assertEqual(app.main(['--selftest']), 1)
                dialog.assert_not_called(); qt.assert_not_called()
                self.assertEqual(emit.call_count, 3)

    def test_old_upload_callback_cannot_release_new_upload(self):
        from types import SimpleNamespace
        from clipsync_win.app import Controller
        from clipsync_win.clipboard import Captured
        from clipsync_core.framing import KIND_TEXT
        for outcome in ('on_done', 'on_error'):
            c = SimpleNamespace(client=mock.Mock(), _auth_generation=1, busy=False, last_sig='', _clipboard_revision=0,
                                settings=SimpleNamespace(default_ttl=60, thumbnails=False),
                                window=mock.Mock(), pool=mock.Mock(), _handle_error=mock.Mock(),
                                flash=mock.Mock(), refresh=mock.Mock())
            Controller._upload_captured(c, Captured(KIND_TEXT, b'old'), False)
            old = c.pool.submit.call_args.kwargs[outcome]
            c.client = mock.Mock()
            c._auth_generation += 1
            Controller._upload_captured(c, Captured(KIND_TEXT, b'new'), False)
            new = c.pool.submit.call_args.kwargs['on_done']
            old({} if outcome == 'on_done' else 'error')
            self.assertTrue(c.busy)
            new({})
            self.assertFalse(c.busy)

    def test_early_startup_unwritable_logs_offer_no_fake_path(self):
        from clipsync_win import app
        with tempfile.TemporaryDirectory() as d:
            blocker = Path(d) / 'file'
            blocker.write_text('original')
            with mock.patch.object(app.paths, 'error_log_file', return_value=str(blocker / 'error.log')), mock.patch.object(app.paths, 'default_data_root', return_value=str(blocker)), mock.patch.object(app, 'emit'), mock.patch.object(app, 'QApplication'), mock.patch.object(app.dialog, 'error') as dialog:
                app._early_startup_error(OSError('failure'), False, False)
            self.assertEqual(dialog.call_args.kwargs['log_path'], '')
            self.assertIn('无法写入', dialog.call_args.args[2])
            self.assertEqual(blocker.read_text(), 'original')

    def test_version_does_not_migrate_or_open_data(self):
        from clipsync_win import app
        with mock.patch.object(app.paths, 'migrate_legacy') as migrate, mock.patch.object(app.paths, 'bootstrap_from_settings') as bootstrap, mock.patch.object(app, 'SingleInstanceGuard') as guard, mock.patch.object(app, 'QApplication') as qt, mock.patch.object(app, 'emit') as emit:
            self.assertEqual(app.main(['--version']), 0)
            self.assertEqual(emit.call_args.args[0], f'ClipSync {app.version_string()}')
            migrate.assert_not_called(); bootstrap.assert_not_called()
            guard.assert_not_called(); qt.assert_not_called()

    def test_restart_wait_failure_does_not_write_before_lock(self):
        from clipsync_win import app
        with mock.patch.object(app, 'wait_for_restart_parent', side_effect=OSError('wait failed')), mock.patch.object(app, '_early_startup_error') as early, mock.patch.object(app, 'SingleInstanceGuard') as guard, mock.patch.object(app.paths, 'migrate_legacy') as migrate, mock.patch.object(app.logging_setup, 'setup') as setup, mock.patch.object(app, 'QApplication') as qt, mock.patch.object(app, 'emit') as emit, mock.patch.object(app.dialog, 'error') as dialog:
            qt.instance.return_value = None
            self.assertEqual(app.main(['--restart-parent-pid=123']), 1)
            self.assertIn('wait failed', dialog.call_args.args[2])
            self.assertIn('wait failed', emit.call_args.args[0])
            self.assertNotIn('log_path', dialog.call_args.kwargs)
            dialog.reset_mock(); emit.reset_mock(); qt.reset_mock()
            self.assertEqual(app.main(['--restart-parent-pid=123', '--silent']), 1)
            dialog.assert_not_called(); qt.assert_not_called()
            self.assertIn('wait failed', emit.call_args.args[0])
            early.assert_not_called(); guard.assert_not_called()
            migrate.assert_not_called(); setup.assert_not_called()
            self.assertEqual(app.main(['--restart-parent-pid=123', '--selftest']), 1)
            early.assert_called_once()

    def test_single_instance_os_error_reported_in_gui_and_silent(self):
        from clipsync_win import app
        guard = mock.Mock()
        guard.try_run.side_effect = OSError('mutex failed')
        with mock.patch.object(app.paths, 'migrate_legacy') as migrate, mock.patch.object(app.logging_setup, 'setup') as setup, mock.patch.object(app, '_enable_dpi_awareness'), mock.patch.object(app, 'QApplication'), mock.patch.object(app, 'SingleInstanceGuard', return_value=guard), mock.patch.object(app.dialog, 'error') as dialog, mock.patch.object(app, 'emit') as emit:
            self.assertEqual(app.main([]), 1)
            self.assertIn('mutex failed', dialog.call_args.args[2])
            self.assertNotIn('log_path', dialog.call_args.kwargs)
            self.assertIn('mutex failed', emit.call_args.args[0])
            dialog.reset_mock(); emit.reset_mock()
            self.assertEqual(app.main(['--silent']), 1)
            dialog.assert_not_called()
            self.assertIn('mutex failed', emit.call_args.args[0])
            migrate.assert_not_called(); setup.assert_not_called()

    def test_log_handler_path_only_if_real(self):
        import logging
        from clipsync_win.app import _existing_log_path
        logger = logging.Logger('isolated')
        self.assertEqual(_existing_log_path(logger), '')
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'run.log'
            handler = logging.FileHandler(path, encoding='utf-8')
            logger.addHandler(handler)
            try:
                logger.error('failure')
                self.assertEqual(_existing_log_path(logger), str(path))
            finally:
                handler.close()
                logger.removeHandler(handler)

    def test_quit_cleanup_when_save_fails(self):
        from types import SimpleNamespace
        from clipsync_win.app import Controller
        c = SimpleNamespace(_quitting=False, hotkeys=mock.Mock(), app=mock.Mock(), _save_geometry=mock.Mock(),
                            save_settings=mock.Mock(side_effect=OSError('full')), log=mock.Mock(),
                            set_phase=mock.Mock(), clip_timer=mock.Mock(), sync_timer=mock.Mock(), history_timer=mock.Mock(), latency_timer=mock.Mock(),
                            tray=mock.Mock(), guard=mock.Mock(), pool=SimpleNamespace(_live=[]))
        c._finish_quit = lambda: Controller._finish_quit(c)
        c.pool.shutdown = lambda callback: callback()
        Controller.quit(c)
        c.log.exception.assert_called_once()
        c.tray.hide.assert_called_once()
        c.guard.shutdown.assert_called_once()
        c.clip_timer.stop.assert_called_once()
        c.latency_timer.stop.assert_called_once()
        c.app.quit.assert_called_once()

    def test_restart_failure_keeps_running_and_reports(self):
        from types import SimpleNamespace
        from clipsync_win.app import Controller
        from PyQt6.QtCore import QProcess
        c = SimpleNamespace(_save_geometry=mock.Mock(), save_settings=mock.Mock(),
                            log=mock.Mock(), set_phase=mock.Mock(), window=mock.Mock(), silent=False,
                            quit=mock.Mock(), guard=mock.Mock())
        with mock.patch.object(QProcess, 'startDetached', return_value=(False, 0)), mock.patch('clipsync_win.app.dialog.error') as error:
            Controller.restart_app(c)
        c.quit.assert_not_called()
        c.guard.release.assert_not_called()
        error.assert_called_once()
        c.set_phase.assert_called_once()

    def test_restart_failure_in_silent_mode_does_not_show_dialog(self):
        from types import SimpleNamespace
        from clipsync_win.app import Controller
        from PyQt6.QtCore import QProcess
        c = SimpleNamespace(_save_geometry=mock.Mock(), save_settings=mock.Mock(),
                            log=mock.Mock(), set_phase=mock.Mock(), window=mock.Mock(), silent=True,
                            quit=mock.Mock(), guard=mock.Mock())
        with mock.patch.object(QProcess, 'startDetached', return_value=(False, 0)), mock.patch('clipsync_win.app.dialog.error') as error:
            Controller.restart_app(c)
        error.assert_not_called()
        c.quit.assert_not_called()
        c.set_phase.assert_called_once()

    def test_restart_save_failure_keeps_running(self):
        from types import SimpleNamespace
        from clipsync_win.app import Controller
        from PyQt6.QtCore import QProcess
        c = SimpleNamespace(_save_geometry=mock.Mock(), save_settings=mock.Mock(side_effect=OSError('full')),
                            log=mock.Mock(), set_phase=mock.Mock(), window=mock.Mock(), silent=False,
                            quit=mock.Mock(), guard=mock.Mock())
        with mock.patch.object(QProcess, 'startDetached') as start, mock.patch('clipsync_win.app.dialog.error') as error:
            Controller.restart_app(c)
        start.assert_not_called()
        c.quit.assert_not_called()
        error.assert_called_once()

    def test_restart_success_holds_mutex_until_quit(self):
        from types import SimpleNamespace
        from clipsync_win.app import Controller
        from PyQt6.QtCore import QProcess
        c = SimpleNamespace(_save_geometry=mock.Mock(), save_settings=mock.Mock(),
                            log=mock.Mock(), set_phase=mock.Mock(), window=mock.Mock(), silent=False,
                            quit=mock.Mock(), guard=mock.Mock())
        with mock.patch.object(QProcess, 'startDetached', return_value=(True, 123)) as start:
            Controller.restart_app(c)
        self.assertIn(f'--restart-parent-pid={os.getpid()}', start.call_args.args[1])
        c.guard.release.assert_not_called()
        c.quit.assert_called_once()

    def test_reset_rejects_running_instance_before_migration(self):
        from clipsync_win import app
        guard = mock.Mock()
        guard.mutex.acquire.return_value = False
        with mock.patch.object(app, 'SingleInstanceGuard', return_value=guard), mock.patch.object(paths, 'migrate_legacy') as migration, mock.patch.object(app, '_reset_local_data') as reset, mock.patch.object(app, 'emit'):
            self.assertEqual(app.main(['--reset']), 1)
        migration.assert_not_called()
        reset.assert_not_called()

    def test_reset_main_loads_custom_root_under_guard(self):
        from clipsync_win import app
        with tempfile.TemporaryDirectory() as d:
            config = Path(d) / 'config.json'
            custom = Path(d) / 'custom'; custom.mkdir()
            Settings(storage_root=str(custom)).save(str(config))
            guard = mock.Mock()
            guard.mutex.acquire.return_value = True
            previous = paths._data_root_override
            try:
                paths.set_data_root('')
                with mock.patch.object(app, 'SingleInstanceGuard', return_value=guard), mock.patch.object(paths, 'settings_file', return_value=str(config)), mock.patch.object(paths, 'migrate_legacy'), mock.patch.object(app, 'emit'), mock.patch.object(app, '_reset_local_data', side_effect=lambda: (paths.data_root() == str(custom), 'checked')):
                    self.assertEqual(app.main(['--reset']), 0)
                guard.release.assert_called_once()
            finally:
                paths._data_root_override = previous

    def test_reset_vault_delete_failure_keeps_key_and_retry_path(self):
        from clipsync_win import app
        with tempfile.TemporaryDirectory() as d:
            root = Path(d) / 'custom'; root.mkdir()
            config = Path(d) / 'config.json'
            Settings(storage_root=str(root)).save(str(config))
            vault = root / 'vault.json'
            key = root / 'vault.json.key'
            vault.write_text('secret'); key.write_text('key')
            real_remove = os.remove
            def remove(path):
                if str(path) == str(vault):
                    raise PermissionError('denied')
                return real_remove(path)
            with mock.patch.object(paths, 'settings_file', return_value=str(config)), mock.patch.object(paths, 'data_root', return_value=str(root)), mock.patch.object(paths, 'vault_file', return_value=str(vault)), mock.patch('clipsync_win.app.os.remove', side_effect=remove):
                ok, text = app._reset_local_data()
            self.assertFalse(ok)
            self.assertEqual(vault.read_text(), 'secret')
            self.assertEqual(key.read_text(), 'key')
            self.assertEqual(Settings.load(str(config)).storage_root, str(root))
            self.assertIn(str(vault), text)

    def test_reset_key_delete_failure_is_retryable(self):
        from clipsync_win import app
        with tempfile.TemporaryDirectory() as d:
            root = Path(d) / 'custom'; root.mkdir()
            config = Path(d) / 'config.json'
            vault = root / 'vault.json'; key = root / 'vault.json.key'
            vault.write_text('secret'); key.write_text('key')
            real_remove = os.remove
            def remove(path):
                if str(path) == str(key):
                    raise PermissionError('denied')
                return real_remove(path)
            with mock.patch.object(paths, 'settings_file', return_value=str(config)), mock.patch.object(paths, 'data_root', return_value=str(root)), mock.patch.object(paths, 'vault_file', return_value=str(vault)):
                with mock.patch('clipsync_win.app.os.remove', side_effect=remove):
                    ok, text = app._reset_local_data()
                self.assertFalse(ok)
                self.assertFalse(vault.exists())
                self.assertTrue(key.exists())
                self.assertEqual(Settings.load(str(config)).storage_root, str(root))
                self.assertIn(str(key), text)
                self.assertTrue(app._reset_local_data()[0])
                self.assertFalse(key.exists())

    def test_reset_config_failure_does_not_delete_credentials(self):
        from clipsync_win import app
        with tempfile.TemporaryDirectory() as d:
            root = Path(d) / 'data'; root.mkdir()
            config = Path(d) / 'config.json'
            Settings(storage_root=str(root)).save(str(config))
            original = config.read_bytes()
            vault = root / 'vault.json'; vault.write_text('secret')
            with mock.patch.object(paths, 'settings_file', return_value=str(config)), mock.patch.object(paths, 'data_root', return_value=str(root)), mock.patch.object(paths, 'vault_file', return_value=str(vault)), mock.patch.object(Settings, 'save', side_effect=OSError('commit failed')):
                ok, text = app._reset_local_data()
            self.assertFalse(ok)
            self.assertEqual(config.read_bytes(), original)
            self.assertEqual(vault.read_text(), 'secret')
            self.assertIn('commit failed', text)

    def test_reset_keeps_custom_root_and_blocks_legacy_migration(self):
        from clipsync_win import app
        with tempfile.TemporaryDirectory() as d:
            configdir = Path(d) / 'config'; configdir.mkdir()
            old = Path(d) / 'local' / paths.APP_NAME; old.mkdir(parents=True)
            custom = Path(d) / 'custom'; custom.mkdir()
            config = configdir / 'config.json'
            Settings(storage_root=str(custom)).save(str(config))
            for root in (old, custom):
                (root / 'vault.json').write_text('secret')
                (root / 'vault.json.key').write_text('key')
            with mock.patch.object(paths, 'settings_file', return_value=str(config)), mock.patch.object(paths, 'data_root', return_value=str(custom)), mock.patch.object(paths, 'vault_file', return_value=str(custom / 'vault.json')), mock.patch.object(paths, '_local_base', return_value=str(old.parent)), mock.patch.object(paths, '_IS_WIN', True), mock.patch.dict(os.environ, {'CLIPSYNC_CONFIG_DIR': '', 'CLIPSYNC_DATA_DIR': ''}):
                ok, text = app._reset_local_data()
                self.assertTrue(ok, text)
                reset = Settings.load(str(config))
                self.assertEqual(reset.storage_root, str(custom))
                self.assertFalse(reset.legacy_vault_migration_enabled)
                paths.migrate_legacy()
                self.assertFalse((custom / 'vault.json').exists())
                self.assertFalse((custom / 'vault.json.key').exists())
                self.assertEqual((old / 'vault.json').read_text(), 'secret')
                self.assertEqual((old / 'vault.json.key').read_text(), 'key')
                self.assertIn(str(custom), text)
                self.assertFalse(list(configdir.glob('clipsync-reset-backup-*')))

    def test_cache_confirmation_delegates_to_window(self):
        from types import SimpleNamespace
        from clipsync_win.app import Controller
        c = SimpleNamespace(window=mock.Mock(), _clear_cache_confirmed=mock.Mock())
        Controller.clear_cache(c)
        c.window.request_cache_confirmation.assert_called_once()
        c.window.request_cache_confirmation.call_args.args[0]()
        c._clear_cache_confirmed.assert_called_once_with(None)

    def test_clipboard_read_failure_does_not_escape_auto_tick(self):
        from types import SimpleNamespace
        from clipsync_win.app import Controller
        c = SimpleNamespace(settings=SimpleNamespace(auto_upload=True, auto_max_bytes=1024), client=mock.Mock(),
                            busy=False, log=mock.Mock(), set_phase=mock.Mock(), _sync_capture_pending=None)
        with mock.patch('clipsync_win.app.cb.capture', side_effect=OSError('busy')):
            Controller.auto_tick(c)
            Controller.auto_tick(c)
        c.log.warning.assert_called_once()
        c.set_phase.assert_called_once()

    def test_delete_uses_original_client_and_ignores_stale_completion(self):
        from types import SimpleNamespace
        from clipsync_win.app import Controller
        original = mock.Mock()
        c = SimpleNamespace(window=mock.Mock(), client=original, pool=mock.Mock(), _auth_generation=1,
                            _quitting=False, _ensure=lambda: True, _handle_error=mock.Mock(), flash=mock.Mock(), refresh=mock.Mock())
        c.window.selected_ids.return_value = ['id']
        Controller.delete_selected(c)
        c.pool.submit.assert_not_called()
        callback, item_id = c.window.request_history_confirmation.call_args.args
        self.assertEqual(item_id, ('id',))
        callback()
        c.client = mock.Mock()
        c._auth_generation += 1
        result = c.pool.submit.call_args.args[0]()
        original.delete.assert_not_called()
        self.assertEqual(result, (0, [], 1))
        c.pool.submit.call_args.kwargs['on_done'](result)
        c.flash.assert_called_once()
        c.refresh.assert_not_called()

    def test_history_confirmation_rechecks_identity_and_blocks_duplicates(self):
        from types import SimpleNamespace
        from clipsync_win.app import Controller
        c = SimpleNamespace(window=mock.Mock(), client=mock.Mock(), pool=mock.Mock(), _auth_generation=1,
                            _ensure=lambda: True, _handle_error=mock.Mock(), flash=mock.Mock(), refresh=mock.Mock())
        c.window.selected_ids.return_value = ['first']
        Controller.delete_selected(c)
        callback = c.window.request_history_confirmation.call_args.args[0]
        c.window.selected_ids.return_value = ['second']
        callback()
        c.pool.submit.assert_not_called()
        self.assertIn('删除已取消', c.flash.call_args.args[0])
        self.assertEqual(c.flash.call_args.kwargs['level'], 'warn')
        Controller.clear_all(c)
        callback = c.window.request_history_confirmation.call_args.args[0]
        c._auth_generation += 1
        callback()
        c.pool.submit.assert_not_called()
        self.assertIn('清空已取消', c.flash.call_args.args[0])
        self.assertEqual(c.flash.call_args.kwargs['level'], 'warn')
        Controller.clear_all(c)
        callback = c.window.request_history_confirmation.call_args.args[0]
        callback()
        callback()
        Controller.delete_selected(c)
        self.assertEqual(c.pool.submit.call_count, 1)
        c.pool.submit.call_args.kwargs['on_error'](ValueError('failed'))
        self.assertFalse(c._history_busy)
        c._handle_error.assert_called_once()

    def test_background_resume_retry_limit_and_non_network_errors(self):
        from types import SimpleNamespace
        import requests
        from clipsync_core.client import ApiError
        from clipsync_win.app import Controller
        from clipsync_win.config import Profile
        p = Profile(url='https://example.test', username='alice')
        state = SimpleNamespace(base_url=p.url, username=p.username, device_id='device')
        c = SimpleNamespace(profile=lambda: p, creds=mock.Mock(), _auth_generation=0, _quitting=False,
                            _profile_sig=Controller._profile_sig, _is_background=lambda: True,
                            build_client=mock.Mock(), pool=mock.Mock(), window=mock.Mock(), log=mock.Mock(),
                            _on_ready=mock.Mock(), _on_auth_error=mock.Mock(), _need_login=mock.Mock())
        c.creds.get.return_value = {'saved': True}
        c.bootstrap = lambda retry=0: Controller.bootstrap(c, retry)
        c._is_background = lambda: False
        error = ApiError('offline', code='network_error')
        error.__cause__ = requests.exceptions.ConnectionError('offline')
        client = mock.Mock()
        client.server_info.side_effect = error
        c.build_client.return_value = client
        with mock.patch('clipsync_win.app.dict_to_state', return_value=state), mock.patch('clipsync_win.app.QTimer.singleShot') as timer:
            c.bootstrap()
            for expected in (5000, 15000, 30000, 60000):
                args = c.pool.submit.call_args
                args.kwargs['on_done'](args.args[0]())
                self.assertEqual(timer.call_args.args[0], expected)
                timer.call_args.args[1]()
            args = c.pool.submit.call_args
            args.kwargs['on_done'](args.args[0]())
            self.assertEqual(timer.call_count, 4)
            c._on_auth_error.assert_called_once()
            for exc in (ApiError('unauthorized', status=401), ApiError('tls', code='tls_error'),
                        ApiError('bad config', code='bad_response')):
                client.server_info.side_effect = exc
                c.bootstrap()
                args = c.pool.submit.call_args
                args.kwargs['on_done'](args.args[0]())
            self.assertEqual(timer.call_count, 4)

    def test_resume_stale_retry_and_success(self):
        from types import SimpleNamespace
        from clipsync_win.app import Controller
        from clipsync_win.config import Profile
        p = Profile(url='https://example.test', username='alice')
        state = SimpleNamespace(base_url=p.url, username=p.username, device_id='device')
        c = SimpleNamespace(profile=lambda: p, creds=mock.Mock(), _auth_generation=0, _quitting=False,
                            _profile_sig=Controller._profile_sig, _is_background=lambda: True,
                            build_client=mock.Mock(return_value=mock.Mock()), pool=mock.Mock(),
                            window=mock.Mock(), log=mock.Mock(), _on_ready=mock.Mock(),
                            _on_auth_error=mock.Mock(), _need_login=mock.Mock())
        c.creds.get.return_value = {'saved': True}
        c.bootstrap = lambda retry=0: Controller.bootstrap(c, retry)
        with mock.patch('clipsync_win.app.dict_to_state', return_value=state), mock.patch('clipsync_win.app.QTimer.singleShot') as timer:
            c.bootstrap()
            done = c.pool.submit.call_args.kwargs['on_done']
            done((None, 'offline', True))
            retry = timer.call_args.args[1]
            c._auth_generation += 1
            retry()
            self.assertEqual(c.pool.submit.call_count, 1)
            c.bootstrap()
            args = c.pool.submit.call_args
            args.kwargs['on_done'](args.args[0]())
            c._on_ready.assert_called_once()
            c._quitting = True
            args.kwargs['on_done']((None, 'offline', True))
            self.assertEqual(timer.call_count, 1)

    def test_recovery_early_and_synchronous_failure_clear_cycle(self):
        from types import SimpleNamespace
        from clipsync_win.app import Controller
        from clipsync_win.config import Profile
        p = Profile(url='https://example.test', username='alice')
        state = SimpleNamespace(base_url=p.url, username=p.username)
        c = SimpleNamespace(profile=lambda: p, creds=mock.Mock(), _auth_generation=0, _quitting=False,
                            _profile_sig=Controller._profile_sig, build_client=mock.Mock(), pool=mock.Mock(),
                            window=mock.Mock(), log=mock.Mock(), _on_ready=mock.Mock(),
                            _on_auth_error=mock.Mock(), _need_login=mock.Mock())
        c.creds.get.return_value = {'saved': True}
        for mode in ('missing_config', 'missing_creds', 'invalid_creds', 'mismatch', 'build', 'submit', 'success', 'failure'):
            with self.subTest(mode=mode):
                p.url = '' if mode == 'missing_config' else 'https://example.test'
                c.creds.get.return_value = None if mode == 'missing_creds' else {'saved': True}
                c.build_client.side_effect = OSError('build') if mode == 'build' else None
                c.pool.submit.side_effect = OSError('submit') if mode == 'submit' else None
                parsed = SimpleNamespace(base_url='https://other.test', username='alice') if mode == 'mismatch' else state
                with mock.patch('clipsync_win.app.dict_to_state', side_effect=ValueError('invalid') if mode == 'invalid_creds' else None, return_value=parsed):
                    if mode in ('build', 'submit'):
                        with self.assertRaises(OSError):
                            Controller.bootstrap(c)
                    else:
                        Controller.bootstrap(c)
                        if mode == 'success':
                            c.pool.submit.call_args.kwargs['on_done']((object(), None, False))
                        elif mode == 'failure':
                            c.pool.submit.call_args.kwargs['on_error']('failure')
                self.assertIsNone(c._auth_recovery)

    def test_rebind_uses_validated_resume_retry_path(self):
        from types import SimpleNamespace
        from clipsync_win.app import Controller
        from clipsync_win.config import Profile
        p = Profile(url='https://example.test', username='alice')
        state = SimpleNamespace(base_url=p.url, username=p.username)
        c = SimpleNamespace(profile=lambda: p, creds=mock.Mock(), _auth_generation=0,
                            client=mock.Mock(), _client_sig='old', _client_creds_key='old',
                            cancel_preview=mock.Mock(), window=mock.Mock(), set_phase=mock.Mock(),
                            flash=mock.Mock(), bootstrap=mock.Mock())
        c.creds.get.return_value = {'saved': True}
        with mock.patch('clipsync_win.app.dict_to_state', return_value=state):
            Controller._rebind_client(c)
            c.bootstrap.assert_called_once()
            c.bootstrap.reset_mock()
            state.base_url = 'https://other.test'
            Controller._rebind_client(c)
            c.bootstrap.assert_not_called()

    def test_logout_clears_locally_before_background_revoke(self):
        from types import SimpleNamespace
        from clipsync_win.app import Controller
        from clipsync_win.config import Profile
        p = Profile(url='https://example.test', username='alice')
        state = SimpleNamespace(token='old')
        old = SimpleNamespace(state=state, base_url=p.url, cafile=None, pins=[], allow_insecure_http=False,
                              client_type='pc', device_id='d', device_name='n', timeout=30,
                              session=SimpleNamespace(trust_env=False))
        new = mock.Mock()
        revoked = mock.Mock()
        c = SimpleNamespace(profile=lambda: p, creds=mock.Mock(), _auth_generation=0,
                            _latency_busy=False, last_sig='x', client=old, _client_sig='x',
                            _client_creds_key=p.key(), cancel_preview=mock.Mock(), window=mock.Mock(),
                            pool=mock.Mock(), log=mock.Mock(), _report=mock.Mock())
        with mock.patch('clipsync_win.app.threading.Thread') as thread, \
             mock.patch('clipsync_win.app.ClipSyncClient', return_value=revoked):
            Controller.logout(c)
            self.assertIsNone(c.client)
            c.creds.remove.assert_called_once_with(p.key())
            thread.return_value.start.assert_called_once()
            c.client = new
            state.token = 'changed'
            thread.call_args.kwargs['target']()
            revoked.logout.assert_called_once()
            self.assertEqual(revoked.state.token, 'old')
            self.assertIs(c.client, new)
            c.creds.remove.assert_called_once()
        self.assertIn('尝试撤销', c._report.call_args.args[1])
        c.client = old
        with mock.patch('clipsync_win.app.threading.Thread', side_effect=RuntimeError('failed')):
            Controller.logout(c)
        self.assertIsNone(c.client)
        c.log.warning.assert_called()

    def test_old_login_callback_after_aba_is_ignored(self):
        from types import SimpleNamespace
        from clipsync_win.app import Controller
        from clipsync_win.config import Profile
        profile = Profile(url='https://example.test', username='alice')
        c = SimpleNamespace(window=mock.Mock(), client=mock.Mock(), _client_sig=None, _auth_generation=1,
                            _latency_busy=False, profile=lambda: profile, _profile_sig=Controller._profile_sig,
                            build_client=mock.Mock(return_value=mock.Mock()), pool=mock.Mock(),
                            revoke_temporary_client=mock.Mock(),
                            _on_ready=mock.Mock(), _on_auth_error=mock.Mock())
        Controller._run_auth(c, lambda client: None)
        callback = c.pool.submit.call_args.kwargs['on_done']
        profile.url = 'https://other.test'
        c._auth_generation += 1
        profile.url = 'https://example.test'
        c._auth_generation += 1
        callback(mock.Mock())
        c._on_ready.assert_not_called()

    def test_rebind_allows_same_clipboard_upload_to_new_server(self):
        from types import SimpleNamespace
        from PyQt6.QtCore import QObject
        from clipsync_win.app import Controller
        from clipsync_win.clipboard import Captured
        from clipsync_core.framing import KIND_TEXT
        c = Controller.__new__(Controller)
        QObject.__init__(c)
        c.client = mock.Mock()
        original = c.client
        c._auth_generation = 1
        c._clipboard_revision = 0
        c.busy = False
        c.last_sig = ''
        c.settings = SimpleNamespace(default_ttl=60, thumbnails=False)
        c.window = mock.Mock()
        c.pool = mock.Mock()
        c.refresh = mock.Mock()
        c.flash = mock.Mock()
        c.cancel_preview = mock.Mock()
        c.set_phase = mock.Mock()
        c.creds = mock.Mock()
        c.creds.get.return_value = None
        c.profile = lambda: SimpleNamespace(url='https://b.test', username='bob', server_version='', key=lambda: 'b')
        cap = Captured(KIND_TEXT, b'same')
        c._upload_captured(cap, False)
        first = c.pool.submit.call_args
        first.kwargs['on_done'](first.args[0]())
        original.upload_text.assert_called_once()
        self.assertEqual(c.last_sig, cap.signature())
        c._rebind_client()
        self.assertEqual(c.last_sig, '')
        c.client = mock.Mock()
        c._upload_captured(cap, False)
        second = c.pool.submit.call_args
        second.kwargs['on_done'](second.args[0]())
        c.client.upload_text.assert_called_once()
        self.assertEqual(c.last_sig, cap.signature())

    def test_history_refresh_out_of_order_and_stale_errors(self):
        from types import SimpleNamespace
        from PyQt6.QtCore import QObject
        from clipsync_win.app import Controller
        for operation in ('delete', 'clear'):
            for stale_result in ('done', 'error'):
                with self.subTest(operation=operation, stale_result=stale_result):
                    c = Controller.__new__(Controller)
                    QObject.__init__(c)
                    c.client = mock.Mock()
                    c.client.state = SimpleNamespace(username='alice')
                    c._auth_generation = 1
                    c._quitting = False
                    c.settings = SimpleNamespace(history_limit=5)
                    c.pool = mock.Mock()
                    c.window = mock.Mock()
                    c.window.selected_ids.return_value = ['old']
                    c.profile = lambda: SimpleNamespace(url='https://a.test', username='alice')
                    c._ensure = lambda: True
                    c.flash = mock.Mock()
                    c._handle_error = mock.Mock()
                    c.refresh()
                    old = c.pool.submit.call_args
                    if operation == 'delete':
                        c.delete_selected()
                    else:
                        c.clear_all()
                    c.window.request_history_confirmation.call_args.args[0]()
                    mutation = c.pool.submit.call_args
                    mutation.kwargs['on_done']((1, [], 0) if operation == 'delete' else {'removed': 1})
                    new = c.pool.submit.call_args
                    new.kwargs['on_done'](([], {}, {}))
                    if stale_result == 'done':
                        old.kwargs['on_done']((['old'], {}, {}))
                    else:
                        old.kwargs['on_error']('old error')
                    c.window.set_rows.assert_called_once_with([], {})
                    c._handle_error.assert_not_called()
                    c._auth_generation += 1
                    new.kwargs['on_error']('old authentication')
                    c._handle_error.assert_not_called()

    def test_history_failure_survives_earlier_refresh(self):
        from types import SimpleNamespace
        from PyQt6.QtCore import QObject
        from clipsync_win.app import Controller
        for operation in ('delete', 'clear'):
            for stale_result in ('on_done', 'on_error'):
                with self.subTest(operation=operation, stale_result=stale_result):
                    c = Controller.__new__(Controller)
                    QObject.__init__(c)
                    c.client = mock.Mock()
                    c._auth_generation = 1
                    c.settings = SimpleNamespace(history_limit=5)
                    c.pool = mock.Mock()
                    c.window = mock.Mock()
                    c.window.selected_ids.return_value = ['id']
                    c.profile = lambda: SimpleNamespace(url='https://a.test', username='alice')
                    c._ensure = lambda: True
                    c._handle_error = mock.Mock()
                    c._on_refreshed = mock.Mock()
                    c.refresh()
                    old = c.pool.submit.call_args
                    (c.delete_selected if operation == 'delete' else c.clear_all)()
                    c.window.request_history_confirmation.call_args.args[0]()
                    mutation = c.pool.submit.call_args
                    mutation.kwargs['on_error']('offline')
                    old.kwargs[stale_result](([], {}, {}) if stale_result == 'on_done' else 'old failure')
                    c._handle_error.assert_called_once_with('offline', '删除失败，部分条目可能已删除' if operation == 'delete' else '清空失败')
                    c._on_refreshed.assert_not_called()
                    c.refresh()
                    latest = c.pool.submit.call_args
                    latest.kwargs['on_done'](([], {}, {}))
                    c._on_refreshed.assert_called_once()

    def test_old_upload_and_refresh_callbacks_after_aba_are_ignored(self):
        from types import SimpleNamespace
        from clipsync_win.app import Controller
        from clipsync_win.clipboard import Captured
        from clipsync_core.framing import KIND_TEXT
        original = mock.Mock()
        c = SimpleNamespace(client=original, _auth_generation=1, busy=False, last_sig='', _clipboard_revision=0,
                            settings=SimpleNamespace(default_ttl=60, thumbnails=False, history_limit=5),
                            window=mock.Mock(), pool=mock.Mock(), _handle_error=mock.Mock(),
                            flash=mock.Mock(), refresh=mock.Mock(), _on_refreshed=mock.Mock())
        Controller._upload_captured(c, Captured(KIND_TEXT, b'text'), False)
        upload = c.pool.submit.call_args
        Controller.refresh(c)
        refresh = c.pool.submit.call_args
        c.client = mock.Mock()
        c._auth_generation += 1
        c.client = original
        c._auth_generation += 1
        upload.kwargs['on_done']({})
        refresh.kwargs['on_done'](([], {}, {}))
        self.assertEqual(c.last_sig, '')
        c._on_refreshed.assert_not_called()
        c.refresh.assert_not_called()

    def test_storage_save_failure_preserves_source_and_allows_retry(self):
        from types import SimpleNamespace
        from clipsync_win.app import Controller
        with tempfile.TemporaryDirectory() as d:
            old, new = Path(d) / 'old', Path(d) / 'new'
            old.mkdir(); new.mkdir()
            (old / 'vault.json').write_text('{"profiles":{}}')
            c = SimpleNamespace(settings=Settings(), save_settings=mock.Mock(side_effect=[OSError('denied'), None]),
                                notify=mock.Mock(), log=mock.Mock())
            with mock.patch.object(paths, 'data_root', return_value=str(old)), mock.patch.object(paths, 'default_data_root', return_value=str(old)), mock.patch('clipsync_win.app.logging_setup.reconfigure'), mock.patch('clipsync_win.app.registry.write_env_notes'), mock.patch.object(paths, 'ensure_layout'), mock.patch.object(paths, 'vault_file', return_value=str(new / 'vault.json')), mock.patch.object(Settings, 'apply_paths'):
                self.assertFalse(Controller.change_storage_root(c, str(new)))
                self.assertFalse((new / 'vault.json').exists())
                self.assertTrue((old / 'vault.json').exists())
                self.assertTrue(Controller.change_storage_root(c, str(new)))

    def test_manual_large_file_and_read_failure(self):
        from types import SimpleNamespace
        from clipsync_win import clipboard
        from clipsync_win.app import Controller
        with tempfile.TemporaryDirectory() as d:
            file = Path(d) / 'large.bin'
            file.write_bytes(b'x' * (8 * 1024 * 1024 + 1))
            url = SimpleNamespace(isLocalFile=lambda: True, toLocalFile=lambda: str(file))
            mime = SimpleNamespace(hasImage=lambda: False, hasUrls=lambda: True, urls=lambda: [url])
            clipboard_mock = SimpleNamespace(mimeData=lambda: mime)
            c = SimpleNamespace(_ensure=lambda: True, _upload_captured=mock.Mock(), _handle_error=mock.Mock(), flash=mock.Mock())
            with mock.patch.object(clipboard.QApplication, 'clipboard', return_value=clipboard_mock):
                Controller.upload_clipboard_manual(c)
            self.assertEqual(len(c._upload_captured.call_args.args[0].data), 8 * 1024 * 1024 + 1)
            with mock.patch('clipsync_win.app.cb.capture', side_effect=PermissionError('denied')):
                Controller.upload_clipboard_manual(c)
            self.assertIn('denied', str(c._handle_error.call_args.args[0]))

    def test_cache_preserves_clipboard_and_reports_failure(self):
        from types import SimpleNamespace
        from clipsync_win.app import Controller
        with tempfile.TemporaryDirectory() as d:
            cache, temp = Path(d) / 'cache', Path(d) / 'temp'
            cache.mkdir(); temp.mkdir()
            keep, fail = temp / 'keep', cache / 'fail'
            keep.write_text('keep'); fail.write_text('fail')
            url = SimpleNamespace(isLocalFile=lambda: True, toLocalFile=lambda: str(keep))
            mime = SimpleNamespace(hasUrls=lambda: True, urls=lambda: [url])
            clipboard = SimpleNamespace(mimeData=lambda: mime)
            c = SimpleNamespace(_report=mock.Mock())
            with mock.patch('clipsync_win.app.QApplication.clipboard', return_value=clipboard), mock.patch.object(paths, 'cache_dir', return_value=str(cache)), mock.patch.object(paths, 'temp_dir', return_value=str(temp)), mock.patch('clipsync_win.app.os.remove', side_effect=PermissionError('denied')):
                Controller._clear_cache_confirmed(c)
            self.assertTrue(keep.exists())
            self.assertTrue(fail.exists())
            self.assertIn('fail', c._report.call_args.args[1])
            self.assertEqual(c._report.call_args.kwargs['level'], 'warn')

    def test_nested_cache_cleanup_preserves_clipboard_reference(self):
        from types import SimpleNamespace
        from clipsync_win.app import Controller
        with tempfile.TemporaryDirectory() as d:
            cache = Path(d) / 'Cache'
            temp = cache / 'temp'
            temp.mkdir(parents=True)
            keep, other = temp / 'keep', cache / 'other'
            keep.write_text('keep')
            other.write_text('delete')
            url = SimpleNamespace(isLocalFile=lambda: True, toLocalFile=lambda: str(keep))
            mime = SimpleNamespace(hasUrls=lambda: True, urls=lambda: [url])
            clipboard = SimpleNamespace(mimeData=lambda: mime)
            c = SimpleNamespace(_report=mock.Mock())
            with mock.patch('clipsync_win.app.QApplication.clipboard', return_value=clipboard), \
                 mock.patch.object(paths, 'cache_dir', return_value=str(cache)), \
                 mock.patch.object(paths, 'temp_dir', return_value=str(temp)):
                Controller._clear_cache_confirmed(c)
                self.assertTrue(keep.exists())
                self.assertFalse(other.exists())
                self.assertEqual(c._report.call_args.kwargs['level'], 'ok')
                mime.hasUrls = lambda: False
                Controller._clear_cache_confirmed(c)
                self.assertFalse(temp.exists())
                self.assertEqual(c._report.call_args.kwargs['level'], 'ok')
                Controller._clear_cache_confirmed(c)
                self.assertEqual(c._report.call_args.kwargs['level'], 'ok')

    def test_image_decode_failure_not_success(self):
        from types import SimpleNamespace
        from clipsync_win.app import Controller
        from clipsync_core.framing import KIND_IMAGE
        c = SimpleNamespace(window=mock.Mock(), client=mock.Mock(), pool=mock.Mock(), _auth_generation=1,
                            _ensure=lambda: True, _handle_error=mock.Mock(), flash=mock.Mock(), last_sig='', _quitting=False)
        c.window.selected_id.return_value = 'id'
        Controller.fetch_item(c, 'id')
        done = c.pool.submit.call_args.kwargs['on_done']
        with mock.patch('clipsync_win.app.cb.set_clipboard', return_value=False):
            done(SimpleNamespace(kind=KIND_IMAGE, body=b'bad', name='', mime=''))
        c._handle_error.assert_called_once()
        c.flash.assert_not_called()
        self.assertEqual(c.last_sig, '')


class WorkerShutdownTests(unittest.TestCase):
    def test_shutdown_waits_and_only_delivers_required_callbacks(self):
        import threading
        from PyQt6.QtCore import QEventLoop, QTimer
        from PyQt6.QtWidgets import QApplication
        from clipsync_win.workers import WorkerPool

        qt = QApplication.instance() or QApplication([])
        pool = WorkerPool()
        gate = threading.Event()
        started = [threading.Event(), threading.Event()]
        observed = []
        loop = QEventLoop()
        def work(index):
            started[index].set()
            gate.wait(5)
            return index
        pool.submit(lambda: work(0), on_done=lambda result: observed.append(('ordinary', result)))
        pool.submit(lambda: work(1), on_done=lambda result: observed.append(('persist', result)),
                    finish_on_shutdown=True)
        self.assertTrue(started[0].wait(2) and started[1].wait(2))
        pool.shutdown(lambda: (observed.append(('drained', len(pool._live))), loop.quit()))
        self.assertEqual(observed, [])
        with self.assertRaises(RuntimeError):
            pool.submit(lambda: None)
        QTimer.singleShot(20, gate.set)
        timeout = QTimer()
        timeout.setSingleShot(True)
        timeout.timeout.connect(loop.quit)
        timeout.start(5000)
        loop.exec()
        timeout.stop()
        gate.set()
        for worker in list(pool._live):
            worker.wait(5000)
        self.assertEqual(observed, [('persist', 1), ('drained', 0)])

    def test_password_result_is_persisted_during_shutdown(self):
        from types import SimpleNamespace
        from clipsync_win.app import Controller
        client = mock.Mock()
        client.state = SimpleNamespace(token='updated')
        c = SimpleNamespace(_ensure=lambda: True, client=client, _auth_generation=1,
            profile=lambda: SimpleNamespace(key=lambda: 'server|user'), pool=mock.Mock(),
            creds=mock.Mock(), _report=mock.Mock(), _handle_error=mock.Mock(),
            _quitting=False, log=mock.Mock())
        Controller.change_password(c, 'old', 'new')
        submitted = c.pool.submit.call_args
        self.assertTrue(submitted.kwargs['finish_on_shutdown'])
        c._quitting = True
        with mock.patch('clipsync_win.app.state_to_dict', return_value={'token': 'updated'}):
            submitted.kwargs['on_done'](submitted.args[0]())
        c.creds.put.assert_called_once_with('server|user', {'token': 'updated'})
        c._report.assert_not_called()

    def test_controller_quit_waits_for_worker_before_closing(self):
        import threading
        from types import SimpleNamespace
        from PyQt6.QtCore import QEventLoop, QTimer
        from PyQt6.QtWidgets import QApplication
        from clipsync_win.app import Controller
        from clipsync_win.workers import WorkerPool

        qt = QApplication.instance() or QApplication([])
        pool = WorkerPool()
        gate, started = threading.Event(), threading.Event()
        callback = mock.Mock()
        def work():
            started.set()
            gate.wait(5)
            return 'uploaded'
        pool.submit(work, on_done=callback)
        self.assertTrue(started.wait(2))
        loop = QEventLoop()
        c = SimpleNamespace(_quitting=False, hotkeys=mock.Mock(), app=mock.Mock(),
            _save_geometry=mock.Mock(), save_settings=mock.Mock(), log=mock.Mock(),
            set_phase=mock.Mock(), clip_timer=mock.Mock(), sync_timer=mock.Mock(), history_timer=mock.Mock(),
            latency_timer=mock.Mock(), tray=mock.Mock(), guard=mock.Mock(), pool=pool)
        c.app.quit.side_effect = loop.quit
        c._finish_quit = lambda: Controller._finish_quit(c)
        Controller.quit(c)
        c.app.quit.assert_not_called()
        c.guard.shutdown.assert_not_called()
        c.tray.hide.assert_not_called()
        QTimer.singleShot(20, gate.set)
        timeout = QTimer()
        timeout.setSingleShot(True)
        timeout.timeout.connect(loop.quit)
        timeout.start(5000)
        loop.exec()
        timeout.stop()
        gate.set()
        for worker in list(pool._live):
            worker.wait(5000)
        self.assertFalse(pool._live)
        callback.assert_not_called()
        c.app.quit.assert_called_once()
        c.guard.shutdown.assert_called_once()
        c.tray.hide.assert_called_once()


if __name__ == '__main__':
    unittest.main()
