import os
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest

os.environ['QT_QPA_PLATFORM'] = 'offscreen'
ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'client'), str(ROOT / 'client' / 'windows')]

from clipsync_core.framing import KIND_FILE, Payload
from clipsync_win.app import Controller


@pytest.fixture
def controller():
    window = Mock()
    window.selected_ids.return_value = ['one', 'two', 'three']
    return SimpleNamespace(window=window, client=Mock(), pool=Mock(), _auth_generation=1,
                           _quitting=False, _ensure=lambda: True, _handle_error=Mock(),
                           flash=Mock(), refresh=Mock())


def test_batch_save_success_avoids_overwrite(controller, tmp_path):
    existing = tmp_path / 'same.txt'
    existing.write_bytes(b'existing')
    controller.client.download.side_effect = lambda item: Payload(KIND_FILE, 'same.txt', 'text/plain', item.encode())
    Controller._save_selected_batch(controller, str(tmp_path), ['one', 'two'])
    job = controller.pool.submit.call_args
    saved, failures, stopped = job.args[0]()
    job.kwargs['on_done']((saved, failures, stopped))
    assert not failures and stopped == 0
    assert existing.read_bytes() == b'existing'
    assert [Path(path).read_bytes() for path in saved] == [b'one', b'two']
    controller.flash.assert_called_once()


def test_batch_save_partial_failure_reports_successes(controller, tmp_path):
    def download(item):
        if item == 'two':
            raise OSError('offline')
        return Payload(KIND_FILE, item + '.txt', 'text/plain', item.encode())
    controller.client.download.side_effect = download
    Controller._save_selected_batch(controller, str(tmp_path), ['one', 'two', 'three'])
    job = controller.pool.submit.call_args
    result = job.args[0]()
    job.kwargs['on_done'](result)
    assert len(result[0]) == 2 and len(result[1]) == 1
    assert 'two' in result[1][0]
    assert controller._handle_error.call_args.args[1] == '已保存 2 项，失败 1 项'


@pytest.mark.parametrize('failure', [False, True])
def test_batch_delete_success_and_partial_failure(controller, failure):
    if failure:
        controller.client.delete.side_effect = lambda item: (_ for _ in ()).throw(OSError('offline')) if item == 'two' else None
    Controller.delete_selected(controller)
    controller.window.request_history_confirmation.call_args.args[0]()
    job = controller.pool.submit.call_args
    result = job.args[0]()
    job.kwargs['on_done'](result)
    assert controller.client.delete.call_args_list == [call('one'), call('two'), call('three')]
    assert result[0] == (2 if failure else 3)
    assert len(result[1]) == int(failure)
    if failure:
        assert controller._handle_error.call_args.args[1] == '已删除 2 项，失败 1 项'
    else:
        controller.flash.assert_called_once()
    controller.refresh.assert_called_once()


def test_batch_delete_account_change_during_confirmation_aborts(controller):
    Controller.delete_selected(controller)
    confirm = controller.window.request_history_confirmation.call_args.args[0]
    controller._auth_generation += 1
    controller.client = Mock()
    confirm()
    controller.pool.submit.assert_not_called()
    controller.flash.assert_called_once()


@pytest.mark.parametrize('operation', ['save', 'delete'])
def test_batch_account_change_mid_work_aborts_remaining(controller, tmp_path, operation):
    original = controller.client
    def switch(item):
        controller._auth_generation += 1
        controller.client = Mock()
        return Payload(KIND_FILE, item + '.txt', 'text/plain', b'data')
    if operation == 'save':
        original.download.side_effect = switch
        Controller._save_selected_batch(controller, str(tmp_path), ['one', 'two', 'three'])
        called = original.download
    else:
        original.delete.side_effect = switch
        Controller.delete_selected(controller)
        controller.window.request_history_confirmation.call_args.args[0]()
        called = original.delete
    job = controller.pool.submit.call_args
    result = job.args[0]()
    job.kwargs['on_done'](result)
    assert called.call_args_list == [call('one')]
    if operation == 'save':
        assert result == ([], [], 3)
        assert list(tmp_path.iterdir()) == []
        expected = '账号已切换或程序退出：已保存 0 项，失败 0 项，未处理 3 项'
    else:
        assert result == (1, [], 2)
        expected = '账号已切换或程序退出：已删除 1 项，失败 0 项，未处理 2 项'
    controller.flash.assert_called_once_with(expected, level='warn')
    controller._handle_error.assert_not_called()
    controller.refresh.assert_not_called()


@pytest.mark.parametrize('operation', ['save', 'delete'])
@pytest.mark.parametrize('fail_first', [False, True])
def test_batch_switch_at_last_item_reports_results(controller, tmp_path, operation, fail_first):
    original = controller.client
    def execute(item):
        if item == 'one' and fail_first:
            raise OSError('first failed')
        if item == 'three':
            controller._auth_generation += 1
            controller.client = Mock()
        return Payload(KIND_FILE, item + '.txt', 'text/plain', b'data')
    if operation == 'save':
        original.download.side_effect = execute
        Controller._save_selected_batch(controller, str(tmp_path), ['one', 'two', 'three'])
    else:
        original.delete.side_effect = execute
        Controller.delete_selected(controller)
        controller.window.request_history_confirmation.call_args.args[0]()
    job = controller.pool.submit.call_args
    result = job.args[0]()
    job.kwargs['on_done'](result)
    assert result[2] == (1 if operation == 'save' else 0)
    if fail_first:
        details, summary = controller._handle_error.call_args.args
        assert 'one: first failed' in details
    else:
        summary = controller.flash.call_args.args[0]
    assert '账号已切换' in summary and f'失败 {int(fail_first)} 项' in summary
    assert f'未处理 {result[2]} 项' in summary
    controller.refresh.assert_not_called()


@pytest.mark.parametrize('operation', ['save', 'delete'])
def test_batch_stopped_reports_prior_failures(controller, tmp_path, operation):
    original = controller.client
    def execute(item):
        if item == 'one':
            raise OSError('first failed')
        controller._auth_generation += 1
        controller.client = Mock()
        return Payload(KIND_FILE, item + '.txt', 'text/plain', b'data')
    if operation == 'save':
        original.download.side_effect = execute
        Controller._save_selected_batch(controller, str(tmp_path), ['one', 'two', 'three'])
    else:
        original.delete.side_effect = execute
        Controller.delete_selected(controller)
        controller.window.request_history_confirmation.call_args.args[0]()
    job = controller.pool.submit.call_args
    result = job.args[0]()
    job.kwargs['on_done'](result)
    details, summary = controller._handle_error.call_args.args
    assert 'one: first failed' in details
    assert '失败 1 项' in summary and f'未处理 {result[2]} 项' in summary
