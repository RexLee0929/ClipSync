"""统一的版本与产品元数据（打包脚本、安装程序、关于对话框共用同一份）。

**版本号的唯一来源是仓库根的 `installer/version.props`**（规范 §十三.8）：
本模块在导入时解析它，安装器 csproj Import 同一份文件，
`tools/build_windows.py` 生成的 exe 版本资源、安装包文件名都由它对齐，
`tools/check_version.py` 闸门校验三处 —— 界面 / 关于框 / 卸载登记 / 安装包永远对得上。
改版本只改 props 一处，任何地方不许再手写版本字面量。
"""

from __future__ import annotations

import re as _re
import sys as _sys
import xml.etree.ElementTree as _ET
from pathlib import Path as _Path

# --------------------------------------------------------------------------- 产品标识
APP_ID = "ClipSync"                       # 内部标识：互斥量、注册表键名、单实例键
APP_NAME = "ClipSync"                     # 可执行文件名（不含扩展名）
# 面向用户的显示名（任务管理器的「描述」列、文件属性、开始菜单、控制面板）。
# 只用英文：任务管理器里 "ClipSync.exe" 后面跟一串中文会显得很杂。
APP_DISPLAY_NAME = "ClipSync"
APP_EXE = f"{APP_NAME}.exe"

PUBLISHER = "ClipSync"
LEGAL_COMPANY = "ClipSync"
AUTHOR = "Rex Lee"                        # 关于框与安装器里的作者
EMAIL = "rexlee@rexleepro.com"            # 界面上的唯一行为是「复制」
TAGLINE = "端到端加密的剪贴板同步"          # 中文副标题（程序名只保留英文）
DESCRIPTION = "端到端加密的剪贴板 / 小文件同步客户端（服务端只存密文）"
COPYRIGHT = "Copyright (c) 2026 Rex Lee"
HOMEPAGE = "https://example.invalid/clipsync"
SUPPORT_URL = HOMEPAGE
UPDATE_URL = HOMEPAGE

# --------------------------------------------------------------------------- 版本号
# 解析 installer/version.props（frozen 包由 clipsync.spec 把 props 塞进 datas，
# 读取失败时保留零值，让自检能够启动并报告错误；自检必须重新验证来源。
def _read_props_version() -> tuple[int, int, int, int]:
    candidates: list[_Path] = []
    base = getattr(_sys, "_MEIPASS", None)
    if base:
        candidates.append(_Path(base) / "version.props")
    # 开发期：本文件在 <root>/client/windows/clipsync_win/，往上四级是仓库根
    if not getattr(_sys, "frozen", False):
        candidates.append(_Path(__file__).resolve().parents[3] / "installer" / "version.props")
    for p in candidates:
        try:
            root = _ET.fromstring(p.read_text(encoding="utf-8"))
            versions = root.findall("./PropertyGroup/Version")
            text = versions[0].text.strip() if len(versions) == 1 and versions[0].text else ""
            if not _re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", text):
                continue
            parts = [int(x) for x in text.split(".")]
            if any(x > 65535 for x in parts) or not any(parts):
                continue
            return tuple(parts + [0])
        except (OSError, UnicodeError, _ET.ParseError, ValueError):
            continue
    return (0, 0, 0, 0)


VERSION_MAJOR, VERSION_MINOR, VERSION_PATCH, VERSION_BUILD = _read_props_version()

# --------------------------------------------------------------------------- 规范相关常量
# Inno Setup 的 AppId，务必保持稳定，否则升级安装会变成两套并存
INNO_APP_ID = "{{7B1F5A2C-3D48-4E9A-9C61-0A8D2E5F4B77}"
APP_ID_PLAIN = "7B1F5A2C-3D48-4E9A-9C61-0A8D2E5F4B77"

# 单实例 / 安装互斥量名（Inno 的 AppMutex 与此保持一致，安装时能安全关闭正在运行的程序）
APP_MUTEX = f"{APP_ID}.AppMutex"
SETUP_MUTEX = f"{APP_ID}.SetupMutex"

# Windows 应用用户模型 ID（任务栏图标归组；与安装脚本写入的注册表项一致）
AUMID = "ClipSync.Desktop.Dev.1" if getattr(_sys, "_clipsync_dev", False) else "ClipSync.Desktop.1"

# 支持的最低 Windows 版本（Inno 的 MinVersion 取同一串）
MIN_WINDOWS = "10.0.17763"                # Windows 10 1809（LTSC 2019）及以后
MIN_WINDOWS_LABEL = "Windows 10 1809 (17763) 或更高版本"

# 卸载登记信息（程序自注册时使用，与安装脚本写入位置保持一致）
# 注意：Inno Setup 会用 AppId 生成自己的键名（{GUID}_is1），两处都要能认
UNINSTALL_KEY = f"Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\{APP_ID}"
INNO_UNINSTALL_KEY = (f"Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall"
                      f"\\{{{APP_ID_PLAIN}}}_is1")


def version_string() -> str:
    """给用户看的版本：1.0.0"""
    version = f"{VERSION_MAJOR}.{VERSION_MINOR}.{VERSION_PATCH}"
    return f"{version} Dev" if getattr(_sys, "_clipsync_dev", False) else version


def version_quad() -> str:
    """四段版本：1.0.0.0（文件版本资源用）"""
    return f"{VERSION_MAJOR}.{VERSION_MINOR}.{VERSION_PATCH}.{VERSION_BUILD}"