import os
import stat
import sys
from types import SimpleNamespace
from pathlib import Path
from unittest import mock

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "client"), str(ROOT / "client" / "windows")]

from clipsync_win.app import _atomic_save_as


def assert_no_temporary_files(directory):
    assert list(directory.glob(".clipsync-save-*")) == []


def test_new_file_is_written(tmp_path):
    target = tmp_path / "new.txt"
    _atomic_save_as(str(target), b"new content")
    assert target.read_bytes() == b"new content"
    assert_no_temporary_files(tmp_path)


def test_existing_file_is_replaced(tmp_path):
    target = tmp_path / "existing.txt"
    target.write_bytes(b"old content")
    _atomic_save_as(str(target), b"new content")
    assert target.read_bytes() == b"new content"
    assert_no_temporary_files(tmp_path)


def test_write_failure_preserves_existing_file(tmp_path):
    target = tmp_path / "existing.txt"
    target.write_bytes(b"old content")
    real_fdopen = os.fdopen

    def failing_writer(fd, mode):
        stream = real_fdopen(fd, mode)
        wrapper = mock.MagicMock()
        wrapper.__enter__.return_value = wrapper
        wrapper.__exit__.side_effect = lambda *args: stream.close()
        wrapper.write.side_effect = OSError("write failure")
        return wrapper

    with mock.patch("clipsync_win.app.os.fdopen", side_effect=failing_writer):
        with pytest.raises(OSError, match="write failure"):
            _atomic_save_as(str(target), b"new content")
    assert target.read_bytes() == b"old content"
    assert_no_temporary_files(tmp_path)


def test_changed_target_is_not_overwritten(tmp_path):
    target = tmp_path / "existing.txt"
    target.write_bytes(b"old content")

    def change_target():
        target.write_bytes(b"changed externally")
        return True

    with pytest.raises(OSError, match="目标文件已变化"):
        _atomic_save_as(str(target), b"new content", still_current=change_target)
    assert target.read_bytes() == b"changed externally"
    assert_no_temporary_files(tmp_path)


def test_stale_callback_cancels_and_preserves_target(tmp_path):
    target = tmp_path / "existing.txt"
    target.write_bytes(b"old content")
    callback = mock.Mock(return_value=False)

    with pytest.raises(OSError, match="账号或选择已变化"):
        _atomic_save_as(str(target), b"new content", still_current=callback)
    callback.assert_called_once_with()
    assert target.read_bytes() == b"old content"
    assert_no_temporary_files(tmp_path)


def test_symlink_target_is_rejected(tmp_path):
    original = tmp_path / "original.txt"
    original.write_bytes(b"original content")
    target = tmp_path / "link.txt"
    try:
        target.symlink_to(original)
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"当前环境不支持创建符号链接: {exc}")
    with pytest.raises(OSError, match="目标不是普通文件"):
        _atomic_save_as(str(target), b"new content")
    assert target.is_symlink()
    assert original.read_bytes() == b"original content"
    assert_no_temporary_files(tmp_path)


def test_symlink_metadata_is_rejected_without_link_privileges(tmp_path):
    target = tmp_path / "link.txt"
    link_metadata = SimpleNamespace(st_mode=stat.S_IFLNK, st_file_attributes=0)
    with mock.patch("clipsync_win.app.os.lstat", return_value=link_metadata):
        with pytest.raises(OSError, match="目标不是普通文件"):
            _atomic_save_as(str(target), b"new content")
    assert not target.exists()
    assert_no_temporary_files(tmp_path)
