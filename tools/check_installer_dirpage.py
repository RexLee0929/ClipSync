"""实机核对：安装位置页「路径非法 → 改对 → 主按钮恢复」与禁用态观感。

    .venv/Scripts/python.exe tools/check_installer_dirpage.py

做法（与 shot_installer 同一套 Win32 手法）：拉起安装器 → 连点「下一步」到
「选择安装位置」页 → 把路径框改成非法值读主按钮状态 → 改成合法值再读一次，
并各存一张截图供人工核对禁用态（自绘按钮必须自己变灰）。
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import os
import subprocess
import sys
import time

try:
    ctypes.windll.user32.SetProcessDPIAware()
except Exception:
    pass

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
SETUP = os.path.join(ROOT, "installer", "winforms", "bin", "Release", "net48", "ClipSync-Setup.exe")
OUT = os.path.join(os.environ.get("TEMP", r"C:\Windows\Temp"), "cs-dirpage-shots")

user32 = ctypes.windll.user32
BM_CLICK = 0x00F5
WM_SETTEXT = 0x000C

PASS, FAIL = [], []


def check(cond: bool, msg: str) -> None:
    (PASS if cond else FAIL).append(msg)
    print(("  [OK]   " if cond else "  [FAIL] ") + msg)


def find_window(title_part: str, timeout: float = 25.0) -> int:
    end = time.time() + timeout
    while time.time() < end:
        found: list[int] = []

        @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
        def cb(hwnd, _):
            if not user32.IsWindowVisible(hwnd):
                return True
            n = user32.GetWindowTextLengthW(hwnd)
            if n:
                buf = ctypes.create_unicode_buffer(n + 1)
                user32.GetWindowTextW(hwnd, buf, n + 1)
                if title_part in buf.value:
                    found.append(hwnd)
            return True

        user32.EnumWindows(cb, 0)
        if found:
            return found[0]
        time.sleep(0.25)
    return 0


def children(hwnd: int) -> list[tuple[int, str, str]]:
    """(句柄, 类名, 文本)"""
    out: list[tuple[int, str, str]] = []

    @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
    def cb(child, _):
        cls = ctypes.create_unicode_buffer(64)
        user32.GetClassNameW(child, cls, 64)
        n = user32.GetWindowTextLengthW(child)
        text = ""
        if n:
            buf = ctypes.create_unicode_buffer(n + 1)
            user32.GetWindowTextW(child, buf, n + 1)
            text = buf.value
        out.append((child, cls.value, text))
        return True

    user32.EnumChildWindows(hwnd, cb, 0)
    return out


def click(hwnd: int, label: str) -> bool:
    for h, _, text in children(hwnd):
        if text == label:
            user32.SendMessageW(h, BM_CLICK, 0, 0)
            return True
    return False


def shot(hwnd: int, name: str) -> None:
    rect = wt.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(rect))
    w, h = rect.right - rect.left, rect.bottom - rect.top

    class BIH(ctypes.Structure):
        _fields_ = [("biSize", ctypes.c_uint32), ("biWidth", ctypes.c_int32),
                    ("biHeight", ctypes.c_int32), ("biPlanes", ctypes.c_uint16),
                    ("biBitCount", ctypes.c_uint16), ("biCompression", ctypes.c_uint32),
                    ("biSizeImage", ctypes.c_uint32), ("biXPelsPerMeter", ctypes.c_int32),
                    ("biYPelsPerMeter", ctypes.c_int32), ("biClrUsed", ctypes.c_uint32),
                    ("biClrImportant", ctypes.c_uint32)]

    hdc = user32.GetWindowDC(hwnd)
    mem = ctypes.windll.gdi32.CreateCompatibleDC(hdc)
    bmp = ctypes.windll.gdi32.CreateCompatibleBitmap(hdc, w, h)
    ctypes.windll.gdi32.SelectObject(mem, bmp)
    user32.PrintWindow(hwnd, mem, 0x00000002)

    bi = BIH()
    bi.biSize = ctypes.sizeof(BIH)
    bi.biWidth = w
    bi.biHeight = -h
    bi.biPlanes = 1
    bi.biBitCount = 32
    buf = ctypes.create_string_buffer(w * h * 4)
    ctypes.windll.gdi32.GetDIBits(mem, bmp, 0, h, buf, ctypes.byref(bi), 0)
    from PIL import Image
    Image.frombuffer("RGBA", (w, h), buf, "raw", "BGRA", 0, 1).convert("RGB").save(
        os.path.join(OUT, name))
    ctypes.windll.gdi32.DeleteObject(bmp)
    ctypes.windll.gdi32.DeleteDC(mem)
    user32.ReleaseDC(hwnd, hdc)


def next_btn(hwnd: int) -> int | None:
    for h, cls, text in children(hwnd):
        # WinForms 的类名是 WindowsForms10.BUTTON.app…，不是原生 "Button"
        if "BUTTON" in cls.upper() and text in ("下一步", "安装"):
            return h
    return None


def edit_box(hwnd: int) -> int | None:
    for h, cls, _ in children(hwnd):
        if "EDIT" in cls.upper():
            return h
    return None


def set_text(hwnd_edit: int, text: str) -> None:
    user32.SendMessageW(hwnd_edit, WM_SETTEXT, 0, ctypes.c_wchar_p(text))
    time.sleep(0.6)


def main() -> int:
    os.makedirs(OUT, exist_ok=True)
    proc = subprocess.Popen([SETUP], cwd=os.path.dirname(SETUP))
    hwnd = find_window("ClipSync 安装")
    if not hwnd:
        print("[错误] 没等到安装器窗口")
        proc.terminate()
        return 1

    try:
        # 欢迎 → 模式 → 许可 → 安装位置
        for _ in range(3):
            click(hwnd, "下一步")
            time.sleep(1.2)

        ed = edit_box(hwnd)
        btn = next_btn(hwnd)
        check(ed is not None, "已到「选择安装位置」页（找到路径输入框）")
        check(btn is not None, "找到主按钮")
        if not ed or not btn:
            return 1

        # 1) 非法路径 → 主按钮必须禁用 + 页内警示（不弹窗）
        set_text(ed, r"relative\path")
        check(not user32.IsWindowEnabled(btn), "非法路径：主按钮已禁用")
        texts = [t for _, _, t in children(hwnd)]
        check(any("完整路径" in t for t in texts), "非法路径：页内出现警示文案")
        shot(hwnd, "01-invalid.png")

        # 2) 改对路径 → 主按钮必须立刻恢复（不能等再点下一步）
        set_text(ed, os.path.join(os.environ.get("TEMP", r"C:\Windows\Temp"),
                                  "clipsync-dirpage-probe"))
        check(user32.IsWindowEnabled(btn), "改对路径：主按钮立刻恢复，不再永久灰死")
        texts = [t for _, _, t in children(hwnd)]
        check(not any("完整路径" in t for t in texts), "改对路径：警示文案已清除")
        shot(hwnd, "02-valid.png")
    finally:
        time.sleep(0.5)
        try:
            proc.terminate()
        except Exception:
            pass

    print(f"\n截图目录：{OUT}")

    # ---- 提权重启后接着走（--resume=N，规范 §三.1）：新实例必须直接落在许可协议页
    print("\n[提权重启后接着走]")
    p2 = subprocess.Popen([SETUP, "--all-users", "--resume=2"], cwd=os.path.dirname(SETUP))
    try:
        h2 = find_window("ClipSync 安装")
        texts: list[str] = []
        if h2:
            time.sleep(2)
            texts = [t for _, _, t in children(h2)]
            shot(h2, "03-resume-license.png")
        check("许可协议" in texts and "欢迎使用 ClipSync 安装向导" not in texts,
              "首屏是「许可协议」，不是欢迎页")
        if h2:
            click(h2, "上一步")
            time.sleep(1.2)
            hint = [t for _, _, t in children(h2) if t.startswith("将安装到")]
            check(bool(hint) and "Program Files" in hint[0],
                  "退到模式页后目录跟着「所有用户」走（Program Files，不是旧的用户目录）")
            if hint and "Program Files" not in hint[0]:
                print("      实际：", hint[0])
    finally:
        time.sleep(0.5)
        try:
            p2.terminate()
        except Exception:
            pass

    if FAIL:
        print(f"未通过 {len(FAIL)} 项")
        return 1
    print(f"全部通过 ✅（{len(PASS)} 项）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
