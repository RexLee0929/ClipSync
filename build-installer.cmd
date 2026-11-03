@echo off
setlocal
cd /d "%~dp0"
set "VER="
for /f "tokens=3 delims=<>" %%a in ('findstr /r /c:"^[ ]*<Version>[0-9]" installer\version.props') do set "VER=%%a"
if "%VER%"=="" goto :fail

echo.
echo ==========================================
echo   ClipSync %VER%  生成安装包
echo ==========================================
echo.

if not exist "artifacts\ClipSync\ClipSync.exe" (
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
        "artifacts\ClipSync-%VER%-setup.exe" >nul
if errorlevel 1 goto :fail

".venv\Scripts\python.exe" tools\check_version.py --stage installer
if errorlevel 1 goto :fail

echo.
echo 安装包已生成：artifacts\ClipSync-%VER%-setup.exe
echo 安装完成后可从「设置 - 应用」卸载，或运行安装目录下的 uninstall.exe。
echo.
pause
exit /b 0

:fail
echo.
echo 构建失败，请查看上方的错误信息。
pause
exit /b 1
