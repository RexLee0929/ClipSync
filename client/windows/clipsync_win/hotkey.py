"""Windows 全局热键（RegisterHotKey + Qt 原生事件过滤）。失败时静默降级。"""

from __future__ import annotations

import ctypes
import sys
from typing import Callable, Dict, List, Tuple

_MODS = {"alt": 0x0001, "ctrl": 0x0002, "control": 0x0002, "shift": 0x0004, "win": 0x0008, "meta": 0x0008}
_MOD_NOREPEAT = 0x4000
WM_HOTKEY = 0x0312

_VK_NAMES = {f"f{i}": 0x6F + i for i in range(1, 25)}
_VK_NAMES.update({"space": 0x20, "enter": 0x0D, "tab": 0x09, "esc": 0x1B, "ins": 0x2D, "del": 0x2E,
                  "home": 0x24, "end": 0x23, "pgup": 0x21, "pgdn": 0x22})


def parse_combo(text: str) -> Tuple[int, int]:
    """'Ctrl+Alt+V' -> (mods, vk)"""
    if not text:
        raise ValueError("空热键")
    parts = [p.strip().lower() for p in text.split("+") if p.strip()]
    mods = 0
    key = ""
    for p in parts:
        if p in _MODS:
            mods |= _MODS[p]
        else:
            key = p
    if not key:
        raise ValueError("缺少按键")
    if key in _VK_NAMES:
        vk = _VK_NAMES[key]
    elif len(key) == 1:
        vk = ord(key.upper())
    else:
        raise ValueError(f"不支持的按键: {key}")
    return mods, vk


class HotkeyManager:
    def __init__(self):
        self.enabled = sys.platform.startswith("win")
        self._filter = None
        self._handlers: Dict[int, Callable[[], None]] = {}
        self._registered: List[Tuple[int, int, int]] = []
        self.error = ""

    def install(self, app, hwnd: int, combos, callback: Callable[[], None]) -> bool:
        """combos: ['Ctrl+Alt+V']，callback 在热键按下时调用。"""
        if getattr(sys, "_clipsync_dev", False):
            self.error = "开发版不支持注册全局热键"
            return False
        if not self.enabled:
            self.error = "非 Windows 平台"
            return False
        try:
            from PyQt6.QtCore import QAbstractNativeEventFilter

            user32 = ctypes.WinDLL("user32", use_last_error=True)
            handlers = {}

            class _MSG(ctypes.Structure):
                _fields_ = [("hwnd", ctypes.c_void_p), ("message", ctypes.c_uint),
                            ("wParam", ctypes.c_size_t), ("lParam", ctypes.c_ssize_t),
                            ("time", ctypes.c_uint32), ("pt_x", ctypes.c_int32), ("pt_y", ctypes.c_int32)]

            class _Filter(QAbstractNativeEventFilter):
                def nativeEventFilter(self, eventType, message):
                    try:
                        if eventType in (b"windows_generic_MSG", b"windows_dispatcher_MSG"):
                            msg = ctypes.cast(int(message), ctypes.POINTER(_MSG)).contents
                            if msg.message == WM_HOTKEY:
                                fn = handlers.get(int(msg.wParam))
                                if fn:
                                    fn()
                    except Exception:
                        pass
                    return False, 0

            for i, combo in enumerate(combos):
                mods, vk = parse_combo(combo)
                hid = 0x1000 + i
                if not user32.RegisterHotKey(ctypes.c_void_p(hwnd), hid, mods | _MOD_NOREPEAT, vk):
                    self.error = f"注册热键 {combo} 失败（可能已被其它程序占用）"
                    continue
                handlers[hid] = callback
                self._registered.append((hwnd, hid, mods | _MOD_NOREPEAT))

            if not handlers:
                return False
            self._filter = _Filter()
            self._handlers = handlers
            app.installNativeEventFilter(self._filter)
            return True
        except Exception as e:
            self.error = str(e)
            return False

    def uninstall(self, app):
        if not self._registered:
            return
        try:
            user32 = ctypes.WinDLL("user32", use_last_error=True)
            for hwnd, hid, _ in self._registered:
                user32.UnregisterHotKey(ctypes.c_void_p(hwnd), hid)
        except Exception:
            pass
        self._registered = []
        if self._filter is not None:
            try:
                app.removeNativeEventFilter(self._filter)
            except Exception:
                pass
            self._filter = None
