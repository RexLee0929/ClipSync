#!/usr/bin/env python3
"""生成 .cmd 批处理（GBK + CRLF）。

规范：`.cmd` 文件是 GBK 编码的，直接用 UTF-8 编辑器改会在 cmd 窗口里出乱码。
所以要改脚本内容就改这里的模板，再跑一次本脚本。

    python tools/write_cmd.py
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "client" / "windows"))

from clipsync_win.version import APP_NAME  # noqa: E402

BUILD = r"""@echo off
setlocal
cd /d "%~dp0"
set "VER="
for /f "tokens=3 delims=<>" %%a in ('findstr /r /c:"^[ ]*<Version>[0-9]" installer\version.props') do set "VER=%%a"
if "%VER%"=="" goto :fail

echo.
echo ==========================================
echo   {app} %VER%  生成程序本体
echo ==========================================
echo.

where py >nul 2>nul
if errorlevel 1 (
    echo [错误] 未找到 Python，请先安装并加入 PATH。
    goto :fail
)

".venv\Scripts\python.exe" -c "import sys" >nul 2>nul
if errorlevel 1 (
    echo [提示] 首次运行：创建虚拟环境 .venv 并安装依赖
    py -3 -m venv .venv
    ".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -q -r client\requirements.txt PyQt6 pyinstaller
)

".venv\Scripts\python.exe" tools\build_windows.py --venv .venv --no-installer
if errorlevel 1 goto :fail

echo.
echo 程序本体已生成：artifacts\{app}\{app}.exe
echo 接着跑 build-installer.cmd 生成安装包。
echo.
pause
exit /b 0

:fail
echo.
echo 构建失败，请查看上方的错误信息。
pause
exit /b 1
"""

BUILD_INSTALLER = r"""@echo off
setlocal
cd /d "%~dp0"
set "VER="
for /f "tokens=3 delims=<>" %%a in ('findstr /r /c:"^[ ]*<Version>[0-9]" installer\version.props') do set "VER=%%a"
if "%VER%"=="" goto :fail

echo.
echo ==========================================
echo   {app} %VER%  生成安装包
echo ==========================================
echo.

if not exist "artifacts\{app}\{app}.exe" (
    echo [错误] 还没有程序本体，请先运行 build.cmd
    goto :fail
)

where dotnet >nul 2>nul
if errorlevel 1 (
    echo [错误] 未找到 .NET SDK，需要 6.0 或更高版本。
    echo        https://dotnet.microsoft.com/download
    goto :fail
)

".venv\Scripts\python.exe" tools\check_version.py --stage exe
if errorlevel 1 goto :fail

echo [1/3] 压缩内嵌 payload.zip ...
".venv\Scripts\python.exe" tools\make_payload.py
if errorlevel 1 goto :fail

echo [2/3] 编译自绘安装向导 ...
dotnet build "installer\winforms\ClipSyncSetup.csproj" -c Release -v minimal
if errorlevel 1 goto :fail

echo [3/3] 复制并校验版本 ...
copy /y "installer\winforms\bin\Release\net48\ClipSync-Setup.exe" ^
        "artifacts\{app}-%VER%-setup.exe" >nul
if errorlevel 1 goto :fail

".venv\Scripts\python.exe" tools\check_version.py --stage installer
if errorlevel 1 goto :fail

echo.
echo 安装包已生成：artifacts\{app}-%VER%-setup.exe
echo 安装完成后可从「设置 - 应用」卸载，或运行安装目录下的 uninstall.exe。
echo.
pause
exit /b 0

:fail
echo.
echo 构建失败，请查看上方的错误信息。
pause
exit /b 1
"""


def write(name: str, template: str) -> None:
    text = template.replace("{app}", APP_NAME)
    path = ROOT / name
    # GBK + CRLF：cmd 只认这个组合，UTF-8 会让中文变问号
    path.write_bytes(text.replace("\n", "\r\n").encode("gbk"))
    print(f"已生成 {path}（GBK / CRLF）")


def main() -> int:
    write("build.cmd", BUILD)
    write("build-installer.cmd", BUILD_INSTALLER)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
