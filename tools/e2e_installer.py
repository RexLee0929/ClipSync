"""安装包端到端验证：静默安装 → 校验文件/注册表/快捷方式 → 自检 → 静默卸载 → 查残留。

    python tools/e2e_installer.py [setup.exe 路径]

规范要求（§四）：自动化测试**不许碰真实安装目录**，一律装进 %TEMP% 隔离目录，
并断言路径确实在 TEMP 下才继续。
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
import winreg

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "client"))
sys.path.insert(0, os.path.join(ROOT, "client", "windows"))

from clipsync_win.version import (  # noqa: E402
    APP_NAME, AUTHOR, EMAIL, version_string,
)

PASS = 0
FAIL = 0
NOTES: list[str] = []

UNINST_KEY = rf"Software\Microsoft\Windows\CurrentVersion\Uninstall\{APP_NAME}"
APP_PATH_KEY = rf"Software\Microsoft\Windows\CurrentVersion\App Paths\{APP_NAME}.exe"
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"


def check(name: str, cond: bool, extra: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [OK]   {name}")
    else:
        FAIL += 1
        NOTES.append(f"{name} {extra}")
        print(f"  [FAIL] {name}  {extra}")


def reg(path: str, name: str) -> str:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path) as k:
            return str(winreg.QueryValueEx(k, name)[0])
    except OSError:
        return ""


def reg_exists(path: str) -> bool:
    try:
        winreg.OpenKey(winreg.HKEY_CURRENT_USER, path).Close()
        return True
    except OSError:
        return False


def kill_instances_under(path: str) -> None:
    """结束「exe 位于 path 之下」的 ClipSync 实例（只按路径匹配，绝不动用户的真实安装）。

    路径通过环境变量传给 PowerShell —— 直接拼进单引号串会因为反斜杠转义写坏
    （实测写成 C:\\\\Users\\\\… 匹配不到任何进程）。
    """
    ps = ("$p = $env:CS_E2E_TARGET; "
          "Get-Process -Name ClipSync -ErrorAction SilentlyContinue | "
          "Where-Object { $_.Path -and $_.Path.StartsWith($p, [StringComparison]::OrdinalIgnoreCase) } | "
          "ForEach-Object { Stop-Process -Id $_.Id -Force }")
    try:
        env = dict(os.environ)
        env["CS_E2E_TARGET"] = path
        subprocess.run(["powershell", "-NoProfile", "-Command", ps],
                       capture_output=True, timeout=90, env=env)
    except Exception:
        pass


def desktop_dir() -> str:
    return subprocess.run(
        ["powershell", "-NoProfile", "-Command", "[Environment]::GetFolderPath('Desktop')"],
        capture_output=True, text=True, timeout=60).stdout.strip()


def main() -> int:
    setup = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else os.path.join(
        ROOT, "artifacts", f"{APP_NAME}-{version_string()}-setup.exe")
    if not os.path.isfile(setup):
        print(f"未找到安装包：{setup}（先跑 tools/build_windows.py）")
        return 1
    print(f"安装包：{setup}  ({os.path.getsize(setup) // 1048576} MB)")

    temp_root = os.environ.get("TEMP", r"C:\Windows\Temp")
    target = os.path.join(temp_root, "clipsync-e2e", "Program")
    data_dir = os.path.join(temp_root, "clipsync-e2e", "Data")

    # 断言隔离：路径必须在 TEMP 下，否则宁可不测（规范 §四）
    if not os.path.normcase(os.path.abspath(target)).startswith(
            os.path.normcase(os.path.abspath(temp_root))):
        print(f"[中止] 测试目录不在 TEMP 下：{target}")
        return 1

    # 上一次跑崩可能留下驻留实例（会挡住静默安装，因为安装不再静默杀进程）；
    # 只清掉「exe 在本测试目录下」的那些，绝不动用户真实安装
    kill_instances_under(target)
    for d in (target, data_dir):
        if os.path.isdir(d):
            shutil.rmtree(d, ignore_errors=True)

    # 记下安装前的开机项，结束时还原
    before_run = reg(RUN_KEY, APP_NAME)

    env = dict(os.environ)
    env["CLIPSYNC_DATA_DIR"] = data_dir
    env["CLIPSYNC_CONFIG_DIR"] = target          # 配置在安装目录
    env["CLIPSYNC_NO_MSGBOX"] = "1"
    env["CLIPSYNC_INSTANCE_TAG"] = "e2e"   # 隔离单实例：本机可能正开着 ClipSync

    print("\n--- 静默安装（装进 TEMP）---")
    p = subprocess.Popen([setup, "--silent", f"/DIR={target}", "/autostart"],
                         env=env, stdin=subprocess.DEVNULL)
    rc = p.wait(timeout=300)
    print(f"退出码 = {rc}")
    check("静默安装成功", rc == 0, f"rc={rc}")
    check("安装目录存在", os.path.isdir(target), target)

    exe = os.path.join(target, f"{APP_NAME}.exe")
    check("主程序存在", os.path.isfile(exe))
    check("依赖目录 _internal 已展开", os.path.isdir(os.path.join(target, "_internal")))
    check("README.md 已装入", os.path.isfile(os.path.join(target, "README.md")))
    check("安装器未预置 config.json",
          not os.path.isfile(os.path.join(target, "config.json")),
          "payload 不该带设置文件（规范 §三.2：由程序首次运行时创建）")
    check("uninstall.exe 已生成（卸载有界面）", os.path.isfile(os.path.join(target, "uninstall.exe")))

    n = sum(len(f) for _, _, f in os.walk(target))
    print(f"安装文件总数 = {n}")
    check("文件数 > 50", n > 50, str(n))

    print("\n--- 注册表 ---")
    check("卸载登记项存在", reg_exists(UNINST_KEY))
    check(f"DisplayVersion = {version_string()}",
          reg(UNINST_KEY, "DisplayVersion") == version_string(), reg(UNINST_KEY, "DisplayVersion"))
    check(f"Publisher = {AUTHOR}", reg(UNINST_KEY, "Publisher") == AUTHOR, reg(UNINST_KEY, "Publisher"))
    check("Contact = 作者邮箱", reg(UNINST_KEY, "Contact") == EMAIL, reg(UNINST_KEY, "Contact"))
    check("UninstallString 指向 uninstall.exe",
          "uninstall.exe" in reg(UNINST_KEY, "UninstallString").lower(),
          reg(UNINST_KEY, "UninstallString"))
    check("App Paths 指向主程序",
          os.path.normcase(reg(APP_PATH_KEY, "")) == os.path.normcase(exe), reg(APP_PATH_KEY, ""))
    run_cmd = reg(RUN_KEY, APP_NAME)
    check("开机自启动已登记（/autostart）", run_cmd != "", run_cmd)
    check("开机自启动带 --silent（静默不弹窗）", "--silent" in run_cmd, run_cmd)

    print("\n--- 快捷方式 ---")
    lnk = os.path.join(desktop_dir(), f"{APP_NAME}.lnk")
    check("桌面快捷方式存在", os.path.isfile(lnk), lnk)
    f_lnk = os.path.join(os.environ.get("APPDATA", ""), "Microsoft", "Windows",
                         "Start Menu", "Programs", f"{APP_NAME}.lnk")
    check("开始菜单快捷方式存在", os.path.isfile(f_lnk), f_lnk)

    print("\n--- 装好的程序能跑 ---")
    r = subprocess.run([exe, "--selftest"], env=env, capture_output=True, timeout=300)
    check("安装目录自检通过", r.returncode == 0, (r.stdout or b"").decode("utf-8", "replace")[-200:])

    out = subprocess.run([exe, "--env"], env=env, capture_output=True, timeout=180)
    text = (out.stdout or b"").decode("utf-8", "replace")
    check("--env 报告的是本次安装目录",
          os.path.normcase(target) in os.path.normcase(text), text[:120])
    check("配置随安装目录（config.json）", "config.json" in text)

    cfg = os.path.join(target, "config.json")
    check("程序首次运行已落盘 config.json", os.path.isfile(cfg),
          "首次启动要写默认配置（规范 §三.2 的前提）")

    print("\n--- 不静默杀进程（规范 §三.1-7）---")
    # 程序开着时静默卸载必须失败退出，而不是无提示地把它杀掉。
    app_proc = subprocess.Popen([exe, "--silent"], env=env, stdin=subprocess.DEVNULL)
    try:
        deadline = time.time() + 30
        while time.time() < deadline and app_proc.poll() is not None:
            time.sleep(0.3)
        time.sleep(5)      # 给它时间真正驻留（托盘 / 单实例锁）
        # 安装侧与卸载侧同一条规矩（规范 §三.1-7）：程序开着时静默安装也必须失败退出
        re_rc = subprocess.run([setup, "--silent", f"/DIR={target}"],
                               env=env, stdin=subprocess.DEVNULL, timeout=300).returncode
        check("程序在运行时静默安装返回非 0", re_rc != 0, f"rc={re_rc}")
        check("安装未把运行中的进程杀掉", app_proc.poll() is None,
              f"进程已退出 rc={app_proc.poll()}")
        up_rc = subprocess.run([os.path.join(target, "uninstall.exe"), "--silent"],
                               stdin=subprocess.DEVNULL, timeout=300).returncode
        check("程序在运行时卸载返回非 0", up_rc != 0, f"rc={up_rc}")
        check("程序没有被无提示杀掉", app_proc.poll() is None,
              f"进程已退出 rc={app_proc.poll()}（说明被静默杀了）")
    finally:
        # 收尾：结束这个实例（只按路径匹配本测试目录），否则后面正常的卸载流程也会被挡住。
        # 放在 finally 里，中途断言异常也不会把驻留实例漏给下一次运行。
        kill_instances_under(target)
        try:
            app_proc.wait(timeout=30)
        except Exception:
            pass
        time.sleep(2)      # 等文件句柄释放

    print("\n--- 静默卸载 ---")
    up = subprocess.Popen([os.path.join(target, "uninstall.exe"), "--silent"],
                          stdin=subprocess.DEVNULL)
    urc = up.wait(timeout=300)
    print(f"退出码 = {urc}")

    # 卸载走的是「先删内容、再由 cmd 延时删目录」的两段式（见 Program.ScheduleCleanup），
    # 目录本身要等父进程退出后才消失 —— 这里轮询等待，别用固定 sleep（会偶发失败）。
    deadline = time.time() + 60
    while time.time() < deadline:
        if not os.path.isfile(exe):
            break
        time.sleep(0.5)
    # 再等目录清空（保留 config.json 属正常：静默卸载默认保留个人配置）
    deadline = time.time() + 30
    while time.time() < deadline:
        if not os.path.isdir(target) or (
                os.path.isdir(target)
                and set(os.listdir(target)) <= {"config.json"}):
            break
        time.sleep(0.5)

    check("卸载退出码 0", urc == 0, f"rc={urc}")
    check("主程序已删除", not os.path.isfile(exe))
    # 静默卸载默认「保留个人数据」→ 目录里只剩 config.json
    if os.path.isdir(target):
        leftover = sorted(os.listdir(target))
        check("安装目录仅剩个人配置", all(x == "config.json" for x in leftover), str(leftover))
    else:
        check("安装目录仅剩个人配置", True, "目录已整体删除")
    check("卸载登记项已删除", not reg_exists(UNINST_KEY))
    check("App Paths 已删除", not reg_exists(APP_PATH_KEY))
    check("开机自启动已清除", reg(RUN_KEY, APP_NAME) == "", reg(RUN_KEY, APP_NAME))
    check("桌面快捷方式已删除", not os.path.isfile(lnk))
    check("开始菜单快捷方式已删除", not os.path.isfile(f_lnk))

    # 收尾：还原开机项、清掉临时目录
    try:
        if before_run:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
                winreg.SetValueEx(k, APP_NAME, 0, winreg.REG_SZ, before_run)
    except OSError:
        pass
    time.sleep(1)
    shutil.rmtree(os.path.join(temp_root, "clipsync-e2e"), ignore_errors=True)

    print(f"\n通过 {PASS} 项，失败 {FAIL} 项")
    for n_ in NOTES:
        print(f"  ! {n_}")
    print("端到端验证通过 ✓" if FAIL == 0 else "端到端验证失败 ✗")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
