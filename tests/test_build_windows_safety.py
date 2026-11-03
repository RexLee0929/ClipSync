import errno
import importlib.util
import stat
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

SCRIPT = Path(__file__).resolve().parents[1] / "tools" / "build_windows.py"
spec = importlib.util.spec_from_file_location("build_windows_safety", SCRIPT)
build = importlib.util.module_from_spec(spec)
spec.loader.exec_module(build)


class PublishSafetyTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.dist = self.root / "ClipSync"
        self.addCleanup(self.temp.cleanup)

    def source(self, name, files):
        root = self.root / name
        for path, content in files.items():
            file = root / path
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_bytes(content)
        return root

    def test_preserves_user_files_and_updates_owned_files(self):
        build._publish_build(self.source("v1", {"ClipSync.exe": b"v1", "_internal/a": b"a"}), self.dist)
        (self.dist / "config.json").write_bytes(b"private")
        (self.dist / "_internal" / "user.txt").write_bytes(b"user")
        build._publish_build(self.source("v2", {"ClipSync.exe": b"v2", "_internal/a": b"b"}), self.dist)
        self.assertEqual((self.dist / "ClipSync.exe").read_bytes(), b"v2")
        self.assertEqual((self.dist / "config.json").read_bytes(), b"private")
        self.assertEqual((self.dist / "_internal/user.txt").read_bytes(), b"user")

    def test_legacy_and_modified_files_rejected(self):
        self.dist.mkdir()
        (self.dist / "ClipSync.exe").write_bytes(b"legacy")
        with self.assertRaises(SystemExit):
            build._publish_build(self.source("legacy", {"ClipSync.exe": b"new"}), self.dist)
        self.assertEqual((self.dist / "ClipSync.exe").read_bytes(), b"legacy")

    def test_legacy_migration_and_next_build(self):
        old = self.source("old", {"ClipSync.exe": b"old", "a.dll": b"dll"})
        self.dist.mkdir()
        (self.dist / "ClipSync.exe").write_bytes(b"old")
        (self.dist / "_internal").mkdir()
        (self.dist / "_internal/a.dll").write_bytes(b"dll")
        (self.dist / "config.json").write_bytes(b"user")
        (self.dist / "_internal/user.txt").write_bytes(b"user")
        toc = self.root / "pyi/clipsync/COLLECT-00.toc"
        toc.parent.mkdir(parents=True)
        toc.write_text(repr(([('ClipSync.exe', str(old / 'ClipSync.exe'), 'EXECUTABLE'),
                              ('a.dll', str(old / 'a.dll'), 'BINARY')],)))
        with patch.object(build, "BUILD", self.root):
            build._publish_build(self.source("v2", {"ClipSync.exe": b"new", "_internal/a.dll": b"newdll"}), self.dist)
            build._publish_build(self.source("v3", {"ClipSync.exe": b"next", "_internal/a.dll": b"nextdll"}), self.dist)
        self.assertEqual((self.dist / "ClipSync.exe").read_bytes(), b"next")
        self.assertEqual((self.dist / "config.json").read_bytes(), b"user")
        self.assertEqual((self.dist / "_internal/user.txt").read_bytes(), b"user")

    def test_legacy_collision_or_modified_file_has_no_destination_effect(self):
        old = self.source("old", {"ClipSync.exe": b"old"})
        self.dist.mkdir()
        (self.dist / "ClipSync.exe").write_bytes(b"changed")
        (self.dist / "unknown").write_bytes(b"user")
        toc = self.root / "pyi/clipsync/COLLECT-00.toc"
        toc.parent.mkdir(parents=True)
        toc.write_text(repr(([('ClipSync.exe', str(old / 'ClipSync.exe'), 'EXECUTABLE')],)))
        with patch.object(build, "BUILD", self.root):
            with self.assertRaises(SystemExit):
                build._publish_build(self.source("v2", {"ClipSync.exe": b"new"}), self.dist)
            (self.dist / "ClipSync.exe").write_bytes(b"old")
            with self.assertRaises(SystemExit):
                build._publish_build(self.source("v3", {"ClipSync.exe": b"new", "unknown": b"new"}), self.dist)
        self.assertEqual((self.dist / "ClipSync.exe").read_bytes(), b"old")
        self.assertEqual((self.dist / "unknown").read_bytes(), b"user")
        self.assertFalse((self.dist / build.MANIFEST).exists())

    def test_legacy_toc_rejects_traversal(self):
        self.dist.mkdir()
        toc = self.root / "pyi/clipsync/COLLECT-00.toc"
        toc.parent.mkdir(parents=True)
        toc.write_text(repr(([('../escape', 'unused', 'DATA')],)))
        with patch.object(build, "BUILD", self.root):
            with self.assertRaises(SystemExit):
                build._publish_build(self.source("v2", {"ClipSync.exe": b"new"}), self.dist)
        self.assertEqual(list(self.dist.iterdir()), [])

    def test_is_link_detects_simulated_attributes(self):
        path = Mock()
        for mode, attrs, expected in (
            (stat.S_IFLNK, 0, True),
            (stat.S_IFDIR, 0x400, True),
            (stat.S_IFDIR, 0, False),
            (stat.S_IFREG, 0, False),
        ):
            with self.subTest(mode=mode, attrs=attrs):
                path.lstat.return_value = SimpleNamespace(st_mode=mode, st_file_attributes=attrs)
                self.assertEqual(build._is_link(path), expected)
        path.lstat.side_effect = FileNotFoundError()
        self.assertFalse(build._is_link(path))

    def test_legacy_toc_rejects_simulated_target_link(self):
        self.dist.mkdir()
        internal = self.dist / "_internal"
        internal.mkdir()
        (internal / "a.dll").write_bytes(b"user")
        toc = self.root / "pyi/clipsync/COLLECT-00.toc"
        toc.parent.mkdir(parents=True)
        toc.write_text(repr(([('a.dll', str(internal / 'a.dll'), 'BINARY')],)))
        source = self.source("v2", {"ClipSync.exe": b"new", "_internal/a.dll": b"newdll"})
        actual_lstat = Path.lstat

        def simulated_lstat(path, *args, **kwargs):
            if path == internal:
                return SimpleNamespace(st_mode=stat.S_IFDIR, st_file_attributes=0x400)
            return actual_lstat(path, *args, **kwargs)

        with patch.object(build, "BUILD", self.root), patch.object(Path, "lstat", simulated_lstat):
            with self.assertRaisesRegex(SystemExit, "目标包含链接"):
                build._publish_build(source, self.dist)
        self.assertEqual((internal / "a.dll").read_bytes(), b"user")
        self.assertFalse((self.dist / "ClipSync.exe").exists())
        self.assertFalse((self.dist / build.MANIFEST).exists())

    def test_legacy_toc_rejects_target_link(self):
        self.dist.mkdir()
        outside = self.source("outside", {"a.dll": b"user"})
        try:
            (self.dist / "_internal").symlink_to(outside, target_is_directory=True)
        except OSError as exc:
            # 只有已知的权限或不支持创建链接的情况才跳过，其他错误应暴露。
            if getattr(exc, "winerror", None) == 1314 or exc.errno in (errno.EACCES, errno.EPERM, errno.ENOSYS, errno.ENOTSUP):
                self.skipTest(f"无法创建真实符号链接：{exc!r} (winerror={getattr(exc, 'winerror', None)})")
            raise
        toc = self.root / "pyi/clipsync/COLLECT-00.toc"
        toc.parent.mkdir(parents=True)
        toc.write_text(repr(([('a.dll', str(outside / 'a.dll'), 'BINARY')],)))
        with patch.object(build, "BUILD", self.root):
            with self.assertRaisesRegex(SystemExit, "目标包含链接"):
                build._publish_build(self.source("v2", {"ClipSync.exe": b"new"}), self.dist)
        self.assertEqual((outside / "a.dll").read_bytes(), b"user")
        self.assertFalse((self.dist / build.MANIFEST).exists())

    def test_rejects_stale_dll_without_changes(self):
        build._publish_build(self.source("v1", {"ClipSync.exe": b"old", "_internal/old.dll": b"dll"}), self.dist)
        before = (self.dist / build.MANIFEST).read_bytes()
        with self.assertRaises(SystemExit):
            build._publish_build(self.source("v2", {"ClipSync.exe": b"new"}), self.dist)
        self.assertEqual((self.dist / "ClipSync.exe").read_bytes(), b"old")
        self.assertEqual((self.dist / "_internal/old.dll").read_bytes(), b"dll")
        self.assertEqual((self.dist / build.MANIFEST).read_bytes(), before)

    def test_invalid_and_case_colliding_manifest_rejected(self):
        import json
        self.dist.mkdir()
        manifest = self.dist / build.MANIFEST
        for data in ({"../escape.dll": "x"}, {"C:/escape.dll": "x"},
                     {"config.json": "x"}, {"_internal/A.dll": "x", "_internal/a.dll": "x"}):
            manifest.write_text(json.dumps(data))
            with self.assertRaises(SystemExit):
                build._publish_build(self.source(f"v{len(list(self.root.iterdir()))}", {"ClipSync.exe": b"new"}), self.dist)
            self.assertFalse((self.dist / "ClipSync.exe").exists())

    def test_replace_failure_leaves_no_backup(self):
        # 不创建任何备份、也不回滚：替换中途失败时只抛错，
        # 已替换的文件保持新内容、未替换的保持旧内容，且不留下备份目录。
        build._publish_build(self.source("v1", {"ClipSync.exe": b"v1", "data": b"old"}), self.dist)
        source = self.source("v2", {"ClipSync.exe": b"v2", "data": b"new"})
        real_replace = build.os.replace
        def replace(src, dst):
            if Path(src) == source / "data":
                raise OSError("模拟失败")
            return real_replace(src, dst)
        with patch.object(build.os, "replace", side_effect=replace):
            with self.assertRaises(OSError):
                build._publish_build(source, self.dist)
        self.assertEqual((self.dist / "data").read_bytes(), b"old")
        leftovers = [p.name for p in self.dist.parent.iterdir()
                     if p.is_dir() and p.name.startswith(".clipsync-backup-")]
        self.assertEqual(leftovers, [])

    def test_user_collision_and_busy_file_rejected(self):
        build._publish_build(self.source("v1", {"ClipSync.exe": b"v1"}), self.dist)
        (self.dist / "config.json").write_bytes(b"secret")
        with self.assertRaises(SystemExit):
            build._publish_build(self.source("v2", {"ClipSync.exe": b"v2", "config.json": b"default"}), self.dist)
        self.assertEqual((self.dist / "ClipSync.exe").read_bytes(), b"v1")
        self.assertEqual((self.dist / "config.json").read_bytes(), b"secret")
        with patch.object(build, "_assert_not_running", side_effect=SystemExit("占用")):
            with self.assertRaises(SystemExit):
                build._publish_build(self.source("v3", {"ClipSync.exe": b"v3"}), self.dist)
        self.assertEqual((self.dist / "ClipSync.exe").read_bytes(), b"v1")

    def test_modified_owned_file_rejected(self):
        build._publish_build(self.source("v1", {"ClipSync.exe": b"v1"}), self.dist)
        (self.dist / "ClipSync.exe").write_bytes(b"changed")
        with self.assertRaises(SystemExit):
            build._publish_build(self.source("v2", {"ClipSync.exe": b"v2"}), self.dist)
        self.assertEqual((self.dist / "ClipSync.exe").read_bytes(), b"changed")


class SyncWhitelistTests(unittest.TestCase):
    def test_write_probes_are_not_published(self):
        sync_script = SCRIPT.parent / "sync_to_code.py"
        sync_spec = importlib.util.spec_from_file_location("sync_to_code_safety", sync_script)
        sync = importlib.util.module_from_spec(sync_spec)
        sync_spec.loader.exec_module(sync)
        with tempfile.TemporaryDirectory() as tmp:
            windows = Path(tmp) / "client" / "windows"
            windows.mkdir(parents=True)
            (windows / ".clipsync-write-probe-test").write_bytes(b"probe")
            (windows / "__init__.py").write_bytes(b"")
            (windows / "main.py").write_bytes(b"source")
            selected = sync.collect_edit(tmp)
        self.assertNotIn("client/windows/.clipsync-write-probe-test", selected)
        self.assertIn("client/windows/__init__.py", selected)
        self.assertIn("client/windows/main.py", selected)


if __name__ == "__main__":
    unittest.main()
