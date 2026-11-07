"""注册表交互（Windows）：开机启动、安装信息登记。

全部走 HKCU，不需要管理员权限；非 Windows 一律安全退化。
  * 开机启动 → HKCU\\...\\Run\\ClipSync，值 = "<exe>" --silent
    （用注册表 Run 而不是「启动」文件夹快捷方式：可精确控制参数、不会闪黑窗口、
      卸载时随 uninsdeletevalue 一并清理）
  * 安装登记 → HKCU\\...\\Uninstall\\ClipSync（便携/自解压形态下由程序自登记）
"""

from __future__ import annotations

import os
import sys

from clipsync_win.version import (
    APP_DISPLAY_NAME, APP_EXE, APP_ID, HOMEPAGE, INNO_UNINSTALL_KEY,
    PUBLISHER, UNINSTALL_KEY, version_quad, version_string,
)

_IS_WIN = sys.platform.startswith("win")

#: 沙箱开关：设成某个 JSON 文件路径时，下面所有注册表读写都落到该文件，
#: **完全不碰真实 HKCU**。用途只有一个 —— 测试（尤其是拉起子进程的实机用例）
#: 不能污染用户真正的开机启动项与环境备忘。生产运行永远不设这个变量。
ENV_SANDBOX = "CLIPSYNC_REGISTRY_SANDBOX"

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_VALUE = APP_ID

# 运行期「环境备忘」：让卸载程序知道用户把数据目录改到了哪里（注册表是 Unicode，省去解析 JSON）
NOTE_KEY = rf"Software\{APP_ID}"
NOTE_DATA_ROOT = "DataRoot"
NOTE_CONFIG_DIR = "ConfigDir"
NOTE_VERSION = "InstalledVersion"


def _winreg():
    sandbox = _sandbox_path()
    if sandbox:
        return _SandboxRegistry(sandbox)
    import winreg  # noqa: PLC0415

    return winreg


class _SandboxRegistry:
    """把注册表操作落到一个 JSON 文件（CLIPSYNC_REGISTRY_SANDBOX 指向它）。

    接口与 registry.py 里用到的 `_winreg()` 子集一致：CreateKeyEx / OpenKey /
    SetValueEx / QueryValueEx / DeleteValue / DeleteKey，外加 `HKEY_CURRENT_USER`
    与几个常量。测试里拉起的子进程靠它做到「注册表读写只进临时文件」。
    """

    HKEY_CURRENT_USER = "HKEY_CURRENT_USER"
    KEY_SET_VALUE = 2
    REG_SZ = 1
    REG_DWORD = 4

    def __init__(self, path: str):
        self._path = path
        self._data = self._load()

    def _load(self) -> dict:
        try:
            import json

            with open(self._path, "r", encoding="utf-8") as f:
                raw = json.load(f)
            return {k: {n: tuple(v) for n, v in vals.items()} for k, vals in raw.items()}
        except Exception:
            return {}

    def _save(self):
        try:
            import json

            with open(self._path, "w", encoding="utf-8") as f:
                json.dump({k: {n: list(v) for n, v in vals.items()}
                           for k, vals in self._data.items()}, f)
        except Exception:
            pass

    def CreateKeyEx(self, root, path, reserved=0, access=0):
        self._data.setdefault(path, {})
        self._save()
        return _SandboxKey(path)

    def OpenKey(self, root, path):
        if path not in self._data:
            raise FileNotFoundError(path)
        return _SandboxKey(path)

    def SetValueEx(self, key, name, reserved, kind, value):
        self._data.setdefault(key.path, {})[name] = (value, kind)
        self._save()

    def QueryValueEx(self, key, name):
        try:
            return self._data[key.path][name]
        except KeyError:
            raise FileNotFoundError(name) from None

    def DeleteValue(self, key, name):
        try:
            del self._data[key.path][name]
        except KeyError:
            raise FileNotFoundError(name) from None
        self._save()

    def DeleteKey(self, root, path):
        try:
            del self._data[path]
        except KeyError:
            raise FileNotFoundError(path) from None
        self._save()


class _SandboxKey:
    def __init__(self, path: str):
        self.path = path

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def _sandbox_path() -> str:
    """沙箱文件路径（未启用时返回空串）。"""
    if getattr(sys, "_clipsync_dev", False):
        from clipsync_win import paths
        return os.path.join(paths.config_dir(), "registry.json")
    return (os.environ.get(ENV_SANDBOX) or "").strip()


# --------------------------------------------------------------------------- 开机启动
def _entry_script() -> str:
    """源码运行时真正要启动的入口脚本（打包后不用）。"""
    return os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "main.py")


def autostart_target(flags: str = "--silent") -> str:
    """开机启动要执行的完整命令行。

    打包形态：直接调用 exe（GUI 程序，不会闪黑窗口）。
    源码形态：调用同一解释器目录下的 pythonw.exe，避免弹出控制台。
    """
    flags = (flags or "").strip()
    if getattr(sys, "frozen", False):
        exe = os.path.abspath(sys.executable)
        cmd = f'"{exe}"'
    else:
        exe = os.path.abspath(sys.executable)
        pyw = os.path.join(os.path.dirname(exe), "pythonw.exe")
        if os.path.exists(pyw):
            exe = pyw
        cmd = f'"{exe}" "{_entry_script()}"'
    return f"{cmd} {flags}".strip()


def is_autostart_enabled() -> bool:
    if getattr(sys, "_clipsync_dev", False):
        return False
    if not _IS_WIN:
        return False
    try:
        wr = _winreg()
        with wr.OpenKey(wr.HKEY_CURRENT_USER, RUN_KEY) as k:
            val, _ = wr.QueryValueEx(k, RUN_VALUE)
            return bool(val)
    except FileNotFoundError:
        return False
    except OSError:
        return False


def set_autostart(on: bool, flags: str = "--silent") -> bool:
    """写入 / 取消开机启动。返回是否操作成功。"""
    if getattr(sys, "_clipsync_dev", False):
        return not on
    if not _IS_WIN:
        return False
    try:
        wr = _winreg()
        with wr.CreateKeyEx(wr.HKEY_CURRENT_USER, RUN_KEY, 0, wr.KEY_SET_VALUE) as k:
            if on:
                wr.SetValueEx(k, RUN_VALUE, 0, wr.REG_SZ, autostart_target(flags))
            else:
                try:
                    wr.DeleteValue(k, RUN_VALUE)
                except FileNotFoundError:
                    pass
        return True
    except OSError:
        return False


def sync_autostart(enabled: bool, flags: str = "--silent") -> str:
    """把注册表调到「期望状态」，顺带修掉路径变化导致的过期命令行。

    返回实际结果：on / off / failed。
    """
    if getattr(sys, "_clipsync_dev", False):
        return "failed" if enabled else "off"
    if not _IS_WIN:
        return "off"
    exists = is_autostart_enabled()
    if enabled:
        want = autostart_target(flags)
        if exists and autostart_command() == want:
            return "on"
        return "on" if set_autostart(True, flags) else "failed"
    if exists and not set_autostart(False):
        return "failed"
    return "off"


def autostart_command() -> str:
    """返回注册表里当前记录的命令行（没有则空串），供设置界面展示。"""
    if not _IS_WIN:
        return ""
    try:
        wr = _winreg()
        with wr.OpenKey(wr.HKEY_CURRENT_USER, RUN_KEY) as k:
            val, _ = wr.QueryValueEx(k, RUN_VALUE)
            return str(val)
    except OSError:
        return ""


# --------------------------------------------------------------------------- 安装登记
def write_uninstall_info(uninstaller: str) -> bool:
    """写入控制面板「程序和功能」可见的卸载登记项。

    正常由安装程序写入；此函数服务于「便携版自登记」场景。
    """
    if not _IS_WIN:
        return False
    parts = os.path.split(uninstaller or "")
    try:
        wr = _winreg()
        with wr.CreateKeyEx(wr.HKEY_CURRENT_USER, UNINSTALL_KEY, 0, wr.KEY_SET_VALUE) as k:
            wr.SetValueEx(k, "DisplayName", 0, wr.REG_SZ, APP_DISPLAY_NAME)
            wr.SetValueEx(k, "DisplayVersion", 0, wr.REG_SZ, version_string())
            wr.SetValueEx(k, "Version", 0, wr.REG_DWORD, 0x01000000)
            wr.SetValueEx(k, "DisplayIcon", 0, wr.REG_SZ, os.path.abspath(sys.executable))
            wr.SetValueEx(k, "Publisher", 0, wr.REG_SZ, PUBLISHER)
            wr.SetValueEx(k, "URLInfoAbout", 0, wr.REG_SZ, HOMEPAGE)
            wr.SetValueEx(k, "InstallLocation", 0, wr.REG_SZ, os.path.dirname(os.path.abspath(sys.executable)))
            wr.SetValueEx(k, "NoModify", 0, wr.REG_DWORD, 1)
            wr.SetValueEx(k, "NoRepair", 0, wr.REG_DWORD, 1)
            if uninstaller:
                wr.SetValueEx(k, "UninstallString", 0, wr.REG_SZ, f'"{uninstaller}"')
                wr.SetValueEx(k, "QuietUninstallString", 0, wr.REG_SZ, f'"{uninstaller}" /SILENT')
        return True
    except OSError:
        return False


def read_install_info() -> dict:
    """读取安装登记项（用于「关于 / 检查更新」展示当前安装形态）。

    安装版由 Inno Setup 写 `Uninstall\\{GUID}_is1`，便携版自登记时写 `Uninstall\\ClipSync`，
    两个都可能存在，按顺序找第一个有内容的。
    """
    info = {}
    if not _IS_WIN:
        return info
    for key in (INNO_UNINSTALL_KEY, UNINSTALL_KEY):
        try:
            wr = _winreg()
            with wr.OpenKey(wr.HKEY_CURRENT_USER, key) as k:
                names = ("DisplayName", "DisplayVersion", "InstallLocation",
                         "UninstallString", "Publisher")
                for name in names:
                    try:
                        val, _ = wr.QueryValueEx(k, name)
                        info[name] = val
                    except FileNotFoundError:
                        pass
            if info:
                info["_key"] = key
                return info
        except OSError:
            continue
    return info


def clear_uninstall_info():
    if not _IS_WIN:
        return
    for key in (UNINSTALL_KEY, INNO_UNINSTALL_KEY):
        try:
            _winreg().DeleteKey(_winreg().HKEY_CURRENT_USER, key)
        except OSError:
            pass


# --------------------------------------------------------------------------- 环境备忘
def write_env_notes(data_root: str, config_dir: str) -> bool:
    """把当前数据/配置目录记到 HKCU\\Software\\ClipSync。

    用途：卸载程序据此判断「数据目录是否被用户改到别处」，从而不乱删文件。
    """
    if not _IS_WIN:
        return False
    try:
        wr = _winreg()
        with wr.CreateKeyEx(wr.HKEY_CURRENT_USER, NOTE_KEY, 0, wr.KEY_SET_VALUE) as k:
            wr.SetValueEx(k, NOTE_DATA_ROOT, 0, wr.REG_SZ, os.path.abspath(data_root))
            wr.SetValueEx(k, NOTE_CONFIG_DIR, 0, wr.REG_SZ, os.path.abspath(config_dir))
            wr.SetValueEx(k, NOTE_VERSION, 0, wr.REG_SZ, version_string())
        return True
    except OSError:
        return False


def read_env_note(name: str) -> str:
    if not _IS_WIN:
        return ""
    try:
        wr = _winreg()
        with wr.OpenKey(wr.HKEY_CURRENT_USER, NOTE_KEY) as k:
            val, _ = wr.QueryValueEx(k, name)
            return str(val)
    except OSError:
        return ""


def clear_env_notes():
    if not _IS_WIN:
        return
    try:
        _winreg().DeleteKey(_winreg().HKEY_CURRENT_USER, NOTE_KEY)
    except OSError:
        pass


# --------------------------------------------------------------------------- 其他
def exe_name() -> str:
    return APP_EXE


__all__ = [
    "autostart_command", "autostart_target", "clear_env_notes", "clear_uninstall_info",
    "exe_name", "is_autostart_enabled", "read_env_note", "read_install_info",
    "set_autostart", "sync_autostart", "write_env_notes", "write_uninstall_info",
]