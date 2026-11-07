# -*- mode: python ; coding: utf-8 -*-
"""ClipSync Windows 客户端 PyInstaller 打包配置（onedir）。

    pyinstaller clip_sync.spec --noconfirm

产物：dist/ClipSync/ClipSync.exe
"""

import os
import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_submodules

SPEC_DIR = Path(SPECPATH)                 # .../client/windows
CLIENT_DIR = SPEC_DIR.parent              # .../client
PROJECT_ROOT = CLIENT_DIR.parent          # .../ClipSync

sys.path.insert(0, str(SPEC_DIR))
sys.path.insert(0, str(CLIENT_DIR))

from clipsync_win.version import (  # noqa: E402
    APP_NAME, DESCRIPTION, PUBLISHER, VERSION_BUILD, VERSION_MAJOR,
    VERSION_MINOR, VERSION_PATCH, COPYRIGHT,
)

ICON = PROJECT_ROOT / "resources" / "clipsync.ico"
MANIFEST = SPEC_DIR / "clipsync.manifest"

# 剪贴板同步用到的子模块 + 单实例需要的 QtNetwork
hiddenimports = collect_submodules("clipsync_core") + collect_submodules("clipsync_win")
hiddenimports += [
    "PyQt6.QtNetwork",
    "PyQt6.QtCore",
    "PyQt6.QtGui",
    "PyQt6.QtWidgets",
    "cryptography.hazmat.primitives.ciphers.aead",
    "cryptography.hazmat.primitives.kdf.pbkdf2",
    "cryptography.hazmat.primitives.kdf.hkdf",
    "winreg",
]

# 用不到的 Qt 模块，砍掉可以显著减小体积
excludes = [
    "tkinter", "unittest", "pydoc", "doctest", "pytest",
    "PyQt6.QtWebEngineCore", "PyQt6.QtWebEngineWidgets", "PyQt6.QtWebEngineQuick",
    "PyQt6.QtQuick", "PyQt6.QtQuick3D", "PyQt6.QtQml", "PyQt6.QtMultimedia",
    "PyQt6.QtMultimediaWidgets", "PyQt6.QtBluetooth", "PyQt6.QtNfc",
    "PyQt6.QtPositioning", "PyQt6.QtSerialPort", "PyQt6.QtSql", "PyQt6.QtTest",
    "PyQt6.QtSvg", "PyQt6.Qt3DCore", "PyQt6.QtCharts", "PyQt6.QtDataVisualization",
    "PyQt6.QtDesigner", "PyQt6.QtHelp", "PyQt6.QtOpenGL", "PyQt6.QtOpenGLWidgets",
    "PyQt6.QtPrintSupport", "PyQt6.QtSpatialAudio", "PyQt6.QtWebChannel",
    "PyQt6.QtWebSockets", "PyQt6.QtPdf", "PyQt6.QtPdfWidgets", "PyQt6.QtTextToSpeech",
    "PyQt6.QtUiTools", "PyQt6.QtAxContainer",
]

datas = []
if ICON.exists():
    datas.append((str(ICON), "resources"))
# 关于框的文案（规范 §七：文案写在 ABOUT.md 里，不写进代码）
ABOUT = PROJECT_ROOT / "resources" / "ABOUT.md"
if ABOUT.exists():
    datas.append((str(ABOUT), "resources"))
# 版本号的唯一来源（规范 §十三.8）：随包进 exe，运行期 clipsync_win/version.py 解析它
_PROPS = PROJECT_ROOT / "installer" / "version.props"
if not _PROPS.is_file():
    raise SystemExit("缺少 installer/version.props，停止打包")
datas.append((str(_PROPS), "."))
sys.path.insert(0, str(PROJECT_ROOT / "tools"))
from check_version import props_version
from clipsync_win.version import version_string
if not props_version(_PROPS) or props_version(_PROPS) == "0.0.0" or props_version(_PROPS) != version_string():
    raise SystemExit("版本源无效，停止打包")
from build_windows import write_version_file
dev_build = os.environ.get("CLIPSYNC_BUILD_DEV") == "1"
version_file = write_version_file(dev_build)

a = Analysis(
    [str(SPEC_DIR / "main.py")],
    pathex=[str(SPEC_DIR), str(CLIENT_DIR)],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[str(SPEC_DIR / "dev_runtime_hook.py")] if dev_build else [],
    excludes=excludes,
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name=APP_NAME,
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,          # GUI 程序，不弹控制台
    disable_windowed_traceback=False,
    icon=str(ICON) if ICON.exists() else None,
    version=str(version_file),
    manifest=str(MANIFEST) if MANIFEST.exists() else None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name=APP_NAME,
)
