@echo off
setlocal
cd /d "%~dp0"
set "VER="
for /f "tokens=3 delims=<>" %%a in ('findstr /r /c:"^[ ]*<Version>[0-9]" installer\version.props') do set "VER=%%a"
if "%VER%"=="" goto :fail

echo.
echo ==========================================
echo   ClipSync %VER%  生成程序本体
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
echo 程序本体已生成：artifacts\ClipSync\ClipSync.exe
echo 接着跑 build-installer.cmd 生成安装包。
echo.
pause
exit /b 0

:fail
echo.
echo 构建失败，请查看上方的错误信息。
pause
exit /b 1
