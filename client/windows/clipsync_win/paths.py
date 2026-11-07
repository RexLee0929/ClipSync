"""应用目录布局（单一事实来源，全客户端共用）。

本程序的目录策略（遵循《程序本体设计规范》§十）：

  * 程序本体  = 安装目录（exe 所在目录），只读
  * 配置      = <安装目录>\\config.json   ← 设置与 exe 同目录，跟着程序走，方便备份/迁移
                不可写时（例如装到了 Program Files 且未提权）自动回落到 %APPDATA%\\ClipSync，
                并在界面上如实显示实际路径。
  * 保存内容  = 配置目录下的 Storage\\
  * 缓存      = 配置目录下的 Cache\\，临时下载位于 Cache\\temp\\
  * 崩溃转储  = <安装目录>\\error.log     ← 未处理异常时写这里
  * 数据根    = 默认 %LOCALAPPDATA%\\ClipSync，**用户可在设置里改成任意目录**
                （例如 D:\\ClipSyncData）。其下：
                  vault.json   登录凭据（DPAPI 加密）
                  logs\\        运行日志

优先级（逐级覆盖，便于排障与便携部署）：
  环境变量 CLIPSYNC_CONFIG_DIR / CLIPSYNC_DATA_DIR
    > settings.json 里的 storage_root（数据根）
    > 上面的默认值

任何模块都不要自己拼路径，统一从这里取。
"""

from __future__ import annotations

import json
import os
import shutil
import sys

from clipsync_win.version import APP_NAME

_IS_WIN = sys.platform.startswith("win")

ENV_CONFIG_DIR = "CLIPSYNC_CONFIG_DIR"
ENV_DATA_DIR = "CLIPSYNC_DATA_DIR"

# 进程内解析结果缓存（配置目录要探测可写性，不必每次重算）
_config_cache: str = ""
_data_root_override: str = ""


# --------------------------------------------------------------------------- 基础工具
def _adopt(path: str) -> str:
    """确保目录存在并返回它；失败也不抛（由调用方按需处理）。"""
    try:
        os.makedirs(path, exist_ok=True)
    except Exception:
        pass
    return path


def is_dir_writable(path: str) -> bool:
    """真实写一个探针文件来判断可写性（只看 os.access 在 Windows 上不准）。"""
    import tempfile

    probe = None
    try:
        os.makedirs(path, exist_ok=True)
        fd, probe = tempfile.mkstemp(prefix=".clipsync-write-probe-", dir=path)
        os.close(fd)
        os.remove(probe)
        return True
    except OSError:
        if probe is not None:
            try:
                os.remove(probe)
            except OSError:
                pass
        return False


def _roaming_base() -> str:
    if _IS_WIN:
        return os.environ.get("APPDATA") or os.path.expanduser("~")
    return os.environ.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config")


def _local_base() -> str:
    if _IS_WIN:
        return (os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA")
                or os.path.expanduser("~"))
    return os.environ.get("XDG_STATE_HOME") or os.path.join(os.path.expanduser("~"), ".local", "state")


# --------------------------------------------------------------------------- 运行形态
def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def install_dir() -> str:
    """程序本体所在目录：打包后 = exe 目录；源码运行 = client/windows。"""
    if is_frozen():
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def resource_path(*parts: str) -> str:
    """定位随程序分发的只读资源（图标等）。"""
    candidates = []
    meipass = getattr(sys, "_MEIPASS", "")
    if meipass:
        candidates.append(os.path.join(meipass, *parts))
    if is_frozen():
        candidates.append(os.path.join(install_dir(), *parts))
    root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
    candidates.append(os.path.join(root, *parts))
    for path in candidates:
        if os.path.exists(path):
            return path
    return candidates[-1]


# --------------------------------------------------------------------------- 配置目录
def portable_config_dir() -> str:
    """首选位置：安装目录本身（config.json 与 exe 同目录，规范 §十）。"""
    return install_dir()


def config_dir() -> str:
    """配置目录：安装目录（不可写时回落到 %APPDATA%\\ClipSync）。"""
    global _config_cache
    if _config_cache:
        return _config_cache
    if getattr(sys, "_clipsync_dev", False):
        _config_cache = _adopt(os.path.join(_local_base(), "ClipSync-Dev", "config"))
        return _config_cache

    env = (os.environ.get(ENV_CONFIG_DIR) or "").strip()
    if env:
        _config_cache = _adopt(os.path.abspath(env))
        return _config_cache

    portable = portable_config_dir()
    if is_dir_writable(portable):
        _config_cache = portable
    else:
        _config_cache = _adopt(os.path.join(_roaming_base(), APP_NAME))
    return _config_cache


def is_portable_config() -> bool:
    """配置是否真的落在安装目录里（false 表示回落到了 %APPDATA%）。"""
    try:
        return os.path.normcase(config_dir()).startswith(os.path.normcase(install_dir()))
    except Exception:
        return False


def config_fallback_dir() -> str:
    return os.path.join(_roaming_base(), APP_NAME)


# --------------------------------------------------------------------------- 数据根
def default_data_root() -> str:
    if getattr(sys, "_clipsync_dev", False):
        return os.path.join(_local_base(), "ClipSync-Dev", "data")
    env = (os.environ.get(ENV_DATA_DIR) or "").strip()
    if env:
        return os.path.abspath(env)
    return os.path.join(_local_base(), APP_NAME)


def data_root() -> str:
    """数据根目录：用户自定义优先，否则默认位置。"""
    return _data_root_override or default_data_root()


def set_data_root(path: str):
    """设置用户自定义的数据根（空串 = 恢复默认）。立即生效，不做迁移。"""
    global _data_root_override
    if getattr(sys, "_clipsync_dev", False):
        _data_root_override = ""
        return
    path = (path or "").strip()
    _data_root_override = os.path.abspath(os.path.expandvars(os.path.expanduser(path))) if path else ""


def is_custom_data_root() -> bool:
    return bool(_data_root_override) and os.path.normcase(_data_root_override) != os.path.normcase(default_data_root())


def data_dir() -> str:
    """数据根目录（vault.json 所在）。保留旧名以兼容既有调用。"""
    return _adopt(data_root())


def storage_dir() -> str:
    """用户主动保存内容的持久目录；不迁移既有文件。"""
    return _adopt(os.path.join(config_dir(), "Storage"))


def cache_dir() -> str:
    return _adopt(os.path.join(config_dir(), "Cache"))


def log_dir() -> str:
    return _adopt(os.path.join(data_root(), "logs"))


def temp_dir() -> str:
    """进程临时目录：取回的「文件」类型内容会落在这里供粘贴。

    放在缓存目录下而不是系统 %TEMP%，这样缓存位置对临时文件同样成立。
    """
    return _adopt(os.path.join(cache_dir(), "temp"))


# --------------------------------------------------------------------------- 具体文件
def settings_file() -> str:
    """设置文件：exe 同目录的 config.json（规范 §十）。"""
    return os.path.join(config_dir(), "config.json")


def error_log_file() -> str:
    """崩溃转储：exe 同目录的 error.log（规范 §十）。"""
    return os.path.join(config_dir(), "error.log")


def vault_file() -> str:
    return os.path.join(data_root(), "vault.json")


# --------------------------------------------------------------------------- 布局 & 引导
def ensure_layout() -> dict:
    """建立全部目录，返回各路径（失败项也会返回，由 selftest 判定可写性）。"""
    paths = {
        "程序目录": install_dir(),
        "配置目录": config_dir(),
        "数据目录": data_dir(),
        "存储目录": storage_dir(),
        "日志目录": log_dir(),
        "缓存目录": cache_dir(),
        "临时目录": temp_dir(),
    }
    return paths


def describe() -> dict:
    return {
        "install": install_dir(),
        "config": config_dir(),
        "config_portable": is_portable_config(),
        "config_fallback": config_fallback_dir(),
        "data_root": data_root(),
        "data_root_default": default_data_root(),
        "data_root_custom": is_custom_data_root(),
        "storage": storage_dir(),
        "logs": log_dir(),
        "cache": cache_dir(),
        "temp": temp_dir(),
        "settings": settings_file(),
        "vault": vault_file(),
    }


def bootstrap_from_settings() -> str:
    """早期引导：在日志系统起来之前，先读出 settings.json 里的 storage_root。

    只读 json，不 import config（避免循环依赖）。
    """
    global _data_root_override
    _data_root_override = ""
    try:
        with open(settings_file(), "r", encoding="utf-8") as f:
            d = json.load(f)
        set_data_root(str(d.get("storage_root") or ""))
    except Exception:
        pass
    return data_root()


# --------------------------------------------------------------------------- 旧版迁移
def migrate_legacy(config_only: bool = False) -> list:
    """把旧版本的配置文件搬到 exe 同目录的 config.json。

    历史位置（都只在新位置还没有 config.json 时复制，绝不覆盖现有数据）：
      1. <安装目录>\\config\\settings.json  —— 开发期版本
      2. %APPDATA%\\ClipSync\\settings.json —— 更早的版本
    数据目录里的 vault.json 沿用原逻辑。
    """
    actions = []
    if not _IS_WIN or getattr(sys, "_clipsync_dev", False):
        return actions
    # 显式指定了配置/数据目录（便携部署或测试）时不做迁移，避免污染
    if (os.environ.get(ENV_CONFIG_DIR) or "").strip() or (os.environ.get(ENV_DATA_DIR) or "").strip():
        return actions

    target = settings_file()
    if not os.path.exists(target):
        for old in (os.path.join(install_dir(), "config", "settings.json"),
                    os.path.join(config_fallback_dir(), "settings.json")):
            if not os.path.exists(old) or os.path.normcase(old) == os.path.normcase(target):
                continue
            try:
                import tempfile

                os.makedirs(os.path.dirname(target) or ".", exist_ok=True)
                fd, tmp = tempfile.mkstemp(prefix=".config-migrate-", dir=os.path.dirname(target) or ".")
                os.close(fd)
                try:
                    shutil.copy2(old, tmp)
                    if sys.platform.startswith("win"):
                        os.rename(tmp, target)
                    else:
                        os.link(tmp, target)
                finally:
                    if os.path.exists(tmp):
                        os.remove(tmp)
                actions.append(f"设置：{old} → {target}")
                break
            except Exception as exc:
                raise OSError(f"旧配置迁移失败，原文件未修改：{old}：{exc}") from exc

    if config_only:
        return actions
    # 仅显式布尔 false 可阻止旧凭据迁移；无配置或旧配置保留原兼容行为。
    try:
        with open(settings_file(), "r", encoding="utf-8") as f:
            settings = json.load(f)
    except FileNotFoundError:
        settings = {}
    if isinstance(settings, dict) and settings.get("legacy_vault_migration_enabled") is False:
        return actions
    old_data = os.path.join(_local_base(), APP_NAME)
    if os.path.normcase(os.path.abspath(old_data)) != os.path.normcase(os.path.abspath(data_root())):
        names = ("vault.json", "vault.json.key")
        source = [name for name in names if os.path.exists(os.path.join(old_data, name))]
        target = [name for name in names if os.path.exists(os.path.join(data_root(), name))]
        if source and not target:
            for name in move_dir_contents(old_data, data_root(), list(names)):
                actions.append(f"凭据：{os.path.join(old_data, name)} → {os.path.join(data_root(), name)}")
        elif source and target and set(target) != set(source):
            raise ValueError("旧凭据迁移目标不完整，未覆盖任何文件，请检查保管库及密钥")
    return actions


def move_dir_contents(src: str, dst: str, names: list) -> list:
    """复制 src 下指定文件到 dst，用于切换数据目录。

    保留源文件；目标存在同名项时抛出异常，复制失败时清理本次副本。
    """
    import tempfile

    moved = []
    identities = {}
    if os.path.normcase(os.path.abspath(src)) == os.path.normcase(os.path.abspath(dst)):
        return moved
    for name in names:
        if os.path.exists(os.path.join(dst, name)):
            raise FileExistsError(f"目标目录已存在 {name}，未切换数据目录")
    try:
        for name in names:
            s = os.path.join(src, name)
            d = os.path.join(dst, name)
            if not os.path.exists(s):
                continue
            os.makedirs(os.path.dirname(d), exist_ok=True)
            fd, tmp = tempfile.mkstemp(prefix=".vault-migrate-", dir=os.path.dirname(d))
            os.close(fd)
            try:
                shutil.copy2(s, tmp)
                identity = os.stat(tmp)
                if sys.platform.startswith("win"):
                    os.rename(tmp, d)
                else:
                    os.link(tmp, d)
                moved.append(name)
                identities[name] = identity
            finally:
                if os.path.exists(tmp):
                    os.remove(tmp)
    except Exception:
        for name in moved:
            path = os.path.join(dst, name)
            try:
                if os.path.samestat(os.stat(path), identities[name]):
                    os.remove(path)
            except FileNotFoundError:
                pass
        raise
    return moved


__all__ = [
    "ENV_CONFIG_DIR", "ENV_DATA_DIR", "cache_dir", "config_dir", "config_fallback_dir",
    "data_dir", "data_root", "default_data_root", "describe", "ensure_layout",
    "install_dir", "is_custom_data_root", "is_dir_writable", "is_frozen", "is_portable_config",
    "log_dir", "migrate_legacy", "move_dir_contents", "portable_config_dir", "resource_path",
    "set_data_root", "settings_file", "storage_dir", "temp_dir", "vault_file", "bootstrap_from_settings",
]
