import os
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'client'), str(ROOT / 'client' / 'windows')]

from clipsync_win.app import Controller
from clipsync_win.config import Profile


class RecoveryTests(unittest.TestCase):
    def make_controller(self):
        profile = Profile(url='https://example.test', username='alice')
        controller = SimpleNamespace(
            _quitting=False, _auth_generation=0, _latency_busy=False,
            profile=lambda: profile, creds=mock.Mock(), window=mock.Mock(),
            log=mock.Mock(), pool=mock.Mock(), build_client=mock.Mock(),
            _profile_sig=lambda p: p.key(), _on_ready=mock.Mock(),
            _on_auth_error=mock.Mock(), _need_login=mock.Mock())
        controller.creds.get.return_value = {'token': 'fake'}
        controller.bootstrap = lambda retry=0: Controller.bootstrap(controller, retry)
        return controller

    def test_single_flight_bounded_retry_and_new_cycle(self):
        c = self.make_controller()
        state = SimpleNamespace(base_url='https://example.test', username='alice')
        timers = []
        with mock.patch('clipsync_win.app.dict_to_state', return_value=state), \
             mock.patch('clipsync_win.app.QTimer.singleShot', side_effect=lambda delay, cb: timers.append(cb)):
            c.bootstrap()
            for i in range(5):
                c.bootstrap()
                self.assertEqual(c.pool.submit.call_count, i + 1)
                c.pool.submit.call_args.kwargs['on_done']((None, 'offline', True))
                c.bootstrap()
                if i < 4:
                    self.assertEqual(c.pool.submit.call_count, i + 1)
                    timers.pop(0)()
            self.assertEqual(c.pool.submit.call_count, 6)
            c._on_auth_error.assert_called_once_with('offline')

    def test_invalidation_and_login_barrier(self):
        c = self.make_controller()
        state = SimpleNamespace(base_url='https://example.test', username='alice')
        with mock.patch('clipsync_win.app.dict_to_state', return_value=state):
            c.bootstrap()
            callback = c.pool.submit.call_args.kwargs['on_done']
            Controller._invalidate_auth_recovery(c)
            callback((object(), None, False))
            c._on_ready.assert_not_called()
            c._login_in_progress = True
            c.bootstrap()
            self.assertEqual(c.pool.submit.call_count, 1)
            c._login_in_progress = False
            c.bootstrap()
            self.assertEqual(c.pool.submit.call_count, 2)

    def test_logout_uses_independent_client_and_state_snapshot(self):
        c = self.make_controller()
        original_state = SimpleNamespace(token='old')
        original = SimpleNamespace(state=original_state, base_url='https://example.test',
                                   cafile=None, pins=[], allow_insecure_http=False,
                                   client_type='pc', device_id='d', device_name='n',
                                   timeout=30, session=SimpleNamespace(trust_env=False))
        c.client = original
        c.cancel_preview = mock.Mock()
        c._report = mock.Mock()
        revoked = mock.Mock()
        def run_thread(**kwargs):
            original_state.token = 'changed'
            kwargs['target']()
            return mock.Mock()
        with mock.patch('clipsync_win.app.ClipSyncClient', return_value=revoked), \
             mock.patch('clipsync_win.app.threading.Thread', side_effect=run_thread):
            Controller.logout(c)
        self.assertIsNot(revoked.state, original_state)
        self.assertEqual(revoked.state.token, 'old')
        revoked.logout.assert_called_once_with()
        self.assertIsNone(c.client)

    def test_logout_snapshot_failure_still_completes_locally(self):
        c = self.make_controller()
        c.client = SimpleNamespace(state=object())
        c.cancel_preview = mock.Mock()
        c._report = mock.Mock()
        with mock.patch('clipsync_win.app.copy.deepcopy', side_effect=RuntimeError('snapshot failed')), \
             mock.patch('clipsync_win.app.threading.Thread') as thread:
            Controller.logout(c)
        self.assertIsNone(c.client)
        c.creds.remove.assert_called_once()
        thread.assert_not_called()
        self.assertIn('未能启动撤销', c._report.call_args.args[1])


if __name__ == '__main__':
    unittest.main()
