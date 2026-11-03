"""静默启动 / 开机启动参数的实机验证（对打包产物或源码都适用）。

    .venv/Scripts/python.exe tests/silent_start_test.py

做的事：
  1. 用 `--silent` 拉起程序（Qt 走 offscreen，不需要真实桌面）；
  2. 等几秒，确认进程活着（没有因为「要弹窗却无处可弹」而退出）；
  3. 读日志，确认启动日志里 静默=True、且记录了托盘/数据目录；
  4. 结束进程，确认退出码正常。
另外验证 `--minimized` 与 `--version`。
"""

from __future__ import annotations

import ast
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EXE = os.path.join(ROOT, "artifacts", "ClipSync", "ClipSync.exe")

PASS, FAIL = [], []


class CommandLineOutputTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, os.path.join(ROOT, "client"))
        sys.path.insert(0, os.path.join(ROOT, "client", "windows"))
        from clipsync_win import app
        cls.app = app

    def test_no_console_and_no_stdout(self):
        with mock.patch.dict(os.environ, {}, clear=True), \
                mock.patch.object(self.app, "attach_console", return_value=False) as attach, \
                mock.patch.object(sys, "stdout", None), \
                mock.patch.object(sys, "stderr", None):
            self.app.emit("版本信息")
        attach.assert_called_once_with()

    def test_no_stdout_uses_stderr(self):
        from io import StringIO
        output = StringIO()
        with mock.patch.dict(os.environ, {}, clear=True), \
                mock.patch.object(self.app, "attach_console", return_value=False), \
                mock.patch.object(sys, "stdout", None), \
                mock.patch.object(sys, "stderr", output):
            self.app.emit("版本信息")
        self.assertEqual(output.getvalue(), "版本信息\n")

    def test_no_console_preserves_redirected_output(self):
        from io import StringIO
        output = StringIO()
        with mock.patch.dict(os.environ, {}, clear=True), \
                mock.patch.object(self.app, "attach_console", return_value=False), \
                mock.patch.object(sys, "stdout", output):
            self.app.emit("版本信息")
        self.assertEqual(output.getvalue(), "版本信息\n")

    def test_console_and_legacy_flag(self):
        from io import StringIO
        for flag in (None, "1"):
            output = StringIO()
            env = {} if flag is None else {"CLIPSYNC_NO_MSGBOX": flag}
            with self.subTest(flag=flag), mock.patch.dict(os.environ, env, clear=True), \
                    mock.patch.object(self.app, "attach_console", return_value=True) as attach, \
                    mock.patch.object(sys, "stdout", output):
                self.app.emit("版本信息")
                self.assertEqual(attach.call_count, 0 if flag else 1)
                self.assertEqual(output.getvalue(), "版本信息\n")

    def test_version_and_env_without_console(self):
        from io import StringIO
        for flag, expected in (("--version", "ClipSync"), ("--env", "环境信息")):
            output = StringIO()
            with self.subTest(flag=flag), mock.patch.dict(os.environ, {}, clear=True), \
                    mock.patch.object(self.app.paths, "bootstrap_from_settings"), \
                    mock.patch.object(self.app, "_env_report", return_value="环境信息"), \
                    mock.patch.object(self.app, "attach_console", return_value=False), \
                    mock.patch.object(sys, "stdout", output):
                self.assertEqual(self.app.main([flag]), 0)
                self.assertIn(expected, output.getvalue())

    def test_silent_blacklist(self):
        root = os.path.join(ROOT, "client", "windows", "clipsync_win")
        forbidden = {"MessageBoxW", "MessageBoxA", "QMessageBox", "QInputDialog", "showMessage"}
        for directory, _, files in os.walk(root):
            for name in files:
                if not name.endswith(".py"):
                    continue
                path = os.path.join(directory, name)
                with open(path, encoding="utf-8") as f:
                    tree = ast.parse(f.read(), filename=path)
                for node in ast.walk(tree):
                    identifier = (node.id if isinstance(node, ast.Name) else
                                  node.attr if isinstance(node, ast.Attribute) else
                                  node.name if isinstance(node, ast.alias) else "")
                    with self.subTest(path=path, line=getattr(node, "lineno", None)):
                        self.assertFalse(identifier in forbidden or identifier.startswith("MB_ICON"),
                                         f"{path}:{getattr(node, 'lineno', '?')}: {identifier}")

    def test_registry_sandbox_isolates_real_hive(self):
        """设了沙箱变量后，注册表读写只进那个临时文件，真实 HKCU 一动不动。"""
        from clipsync_win import registry
        with tempfile.TemporaryDirectory(prefix="cs-sandbox-") as tmp:
            sandbox = os.path.join(tmp, "reg.json")
            before = registry.autostart_command()      # 先读一次真实值（只读）
            with mock.patch.dict(os.environ, {"CLIPSYNC_REGISTRY_SANDBOX": sandbox}):
                self.assertTrue(registry.set_autostart(True, "--silent"))
                self.assertTrue(registry.write_env_notes(tmp, os.path.join(tmp, "config")))
                self.assertTrue(registry.is_autostart_enabled())
                self.assertIn("--silent", registry.autostart_command())
                self.assertEqual(registry.read_env_note("DataRoot"), os.path.abspath(tmp))
                registry.clear_env_notes()
                self.assertEqual(registry.read_env_note("DataRoot"), "")
            self.assertTrue(os.path.exists(sandbox), "沙箱内容落在指定文件里")
            # 关键：真实注册表读回来仍是原值（沙箱期间没被碰过）
            after = registry.autostart_command()
            self.assertEqual(before, after, "真实 HKCU\\Run 未被测试改写")


def check(cond, msg):
    (PASS if cond else FAIL).append(msg)
    print(("  [OK]   " if cond else "  [FAIL] ") + msg)


def _exe_is_current() -> bool:
    """打包产物是否已经带上「注册表沙箱」能力。

    沙箱开关是本轮才加进 registry.py 的；比它旧的 exe 不认 CLIPSYNC_REGISTRY_SANDBOX，
    一旦被拉起就会去写用户真实的 HKCU —— 那正是本测试要避免的污染。
    产物比 registry.py 旧就判定为「不认识沙箱」，改用源码跑（源码必然支持）。
    """
    if not os.path.exists(EXE):
        return False
    try:
        registry_py = os.path.join(ROOT, "client", "windows", "clipsync_win", "registry.py")
        return os.path.getmtime(EXE) >= os.path.getmtime(registry_py)
    except OSError:
        return False


def _cmd(flags):
    if _exe_is_current():
        return [EXE] + flags
    return [sys.executable, os.path.join(ROOT, "client", "windows", "main.py")] + flags


def _env(data_dir):
    e = dict(os.environ)
    e["QT_QPA_PLATFORM"] = "offscreen"
    e["CLIPSYNC_NO_MSGBOX"] = "1"
    # 隔离单实例：本机可能正开着 ClipSync，测试不能被它挡下来
    e["CLIPSYNC_INSTANCE_TAG"] = "selftest"
    e["CLIPSYNC_DATA_DIR"] = data_dir
    e["CLIPSYNC_CONFIG_DIR"] = os.path.join(data_dir, "config")
    # 隔离注册表：被拉起的子进程把开机启动项 / 环境备忘写进这个临时文件，
    # 绝不碰用户真实的 HKCU（程序从启动起就会调 write_env_notes / sync_autostart）。
    e["CLIPSYNC_REGISTRY_SANDBOX"] = os.path.join(data_dir, "registry-sandbox.json")
    return e


def run_short(flags, data_dir, wait=3.0):
    """启动后等待 wait 秒，返回 (是否还活着, 退出码, 输出, 日志文本)。"""
    log_file = os.path.join(data_dir, "logs", "clipsync.log")
    p = subprocess.Popen(_cmd(flags), env=_env(data_dir),
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                         cwd=os.path.dirname(EXE) if _exe_is_current() else ROOT)
    alive = False
    out = b""
    try:
        time.sleep(wait)
        alive = p.poll() is None
    finally:
        if p.poll() is None:
            # PyInstaller 的引导进程会再拉起一个子进程跑真正的程序；
            # 只 terminate 父进程会留下一个孤儿（桌面右下角多个托盘图标，
            # 还会把 artifacts 里的 exe 锁住让下一次构建失败）。按进程树整体杀。
            subprocess.run(["taskkill", "/PID", str(p.pid), "/T", "/F"],
                           capture_output=True)
            try:
                p.wait(timeout=10)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait(timeout=5)
        try:
            out = p.stdout.read() if p.stdout else b""
        except Exception:
            out = b""
        try:
            p.stdout.close()
        except Exception:
            pass
    text = ""
    if os.path.exists(log_file):
        try:
            with open(log_file, "r", encoding="utf-8", errors="replace") as f:
                text = f.read()
        except Exception:
            pass
    return alive, p.returncode, out.decode("utf-8", "replace"), text


def main():
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(CommandLineOutputTest)
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    check(result.wasSuccessful(), "命令行输出与静音清单回归测试")
    target = EXE if _exe_is_current() else os.path.join(ROOT, "client", "windows", "main.py")
    print(f"被测目标：{target}")

    print("\n[A] --version 快速退出")
    r = subprocess.run(_cmd(["--version"]), env=_env(tempfile.mkdtemp(prefix="cs-v-")),
                       capture_output=True, text=True, timeout=60,
                       cwd=os.path.dirname(EXE) if _exe_is_current() else ROOT)
    check(r.returncode == 0, f"--version 退出码 0（实际 {r.returncode}）")
    check("ClipSync" in (r.stdout + r.stderr), "输出版本信息")

    print("\n[B] --silent 启动：后台常驻、不弹窗")
    data = tempfile.mkdtemp(prefix="cs-silent-")
    try:
        alive, code, out, log = run_short(["--silent"], data, wait=3.5)
        check(alive, "--silent 启动后进程常驻（说明没有卡在对话框上）")
        check("启动完成" in log, "日志里有「启动完成」")
        check("静默=True" in log, "日志确认处于静默模式")
        check("Traceback" not in log and "未处理异常" not in log, "日志里没有未处理异常")
        check(os.path.isdir(os.path.join(data, "logs")), "日志写到了指定的数据目录")
    finally:
        shutil.rmtree(data, ignore_errors=True)

    print("\n[C] --minimized 启动：最小化到托盘")
    data = tempfile.mkdtemp(prefix="cs-min-")
    try:
        alive, code, out, log = run_short(["--minimized"], data, wait=3.5)
        check(alive, "--minimized 启动后进程常驻")
        check("静默=False" in log, "--minimized 不算静默（仍允许错误提示）")
    finally:
        shutil.rmtree(data, ignore_errors=True)

    print("\n[D] --reset 清理本机凭据")
    data = tempfile.mkdtemp(prefix="cs-reset-")
    try:
        env = _env(data)
        os.makedirs(os.path.join(data, "config"), exist_ok=True)
        with open(os.path.join(data, "config", "config.json"), "w", encoding="utf-8") as f:
            f.write("{}")
        with open(os.path.join(data, "vault.json"), "w", encoding="utf-8") as f:
            f.write("{}")
        r = subprocess.run(_cmd(["--reset"]), env=env, capture_output=True, text=True, timeout=60,
                           cwd=os.path.dirname(EXE) if _exe_is_current() else ROOT)
        check(r.returncode == 0, f"--reset 退出码 0（实际 {r.returncode}）")
        check(not os.path.exists(os.path.join(data, "vault.json")), "凭据文件已删除")
        config_file = os.path.join(data, "config", "config.json")
        try:
            with open(config_file, encoding="utf-8") as f:
                reset_config = json.load(f)
        except (OSError, ValueError):
            reset_config = {}
        check(os.path.normcase(os.path.abspath(reset_config.get("storage_root", "")))
              == os.path.normcase(os.path.abspath(data))
              and reset_config.get("legacy_vault_migration_enabled") is False,
              "配置已重置并保留数据目录，禁用旧凭据自动迁移")
    finally:
        shutil.rmtree(data, ignore_errors=True)

    print("\n" + "=" * 60)
    # 子进程的注册表读写已由 CLIPSYNC_REGISTRY_SANDBOX 落到各自 data 目录里的
    # 临时文件，随各用例的 shutil.rmtree 一并清掉；这里**不要**再去动真实注册表
    # （旧版会调用 clear_env_notes() 删用户的 HKCU\Software\ClipSync ——
    #   正是本测试此前污染用户环境的那一步）。

    print(f"通过 {len(PASS)} 项，失败 {len(FAIL)} 项")
    for f in FAIL:
        print(f"  × {f}")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
