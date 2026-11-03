"""系统标题栏 + DWM 换色（《程序本体设计规范》§四）。

主窗口与所有对话框共用同一套 —— 规范 §七.2 要求对话框的标题栏
「与主窗口同一套 DWM 定制」，所以这段不能各写一份。

    33 DWMWA_WINDOW_CORNER_PREFERENCE : 圆角
    34 DWMWA_BORDER_COLOR              : 边框色
    35 DWMWA_CAPTION_COLOR             : 标题栏底色 = 内容区底色（关键，融成一体）
    36 DWMWA_TEXT_COLOR                : 标题文字色

Win10 1809+ / Win11 才支持，老系统全部吞异常退回系统默认，不崩。
"""

from __future__ import annotations

import sys


def _colorref(hex_color: str) -> int:
    """DWM 用 COLORREF（0x00BBGGRR），不是 RGB。"""
    r = int(hex_color[1:3], 16)
    g = int(hex_color[3:5], 16)
    b = int(hex_color[5:7], 16)
    return (b << 16) | (g << 8) | r


def apply_dwm_titlebar(widget, border: str = None, caption: str = None, text: str = None):
    """给一个 QWidget（窗口）套上 DWM 标题栏定制。

    参数不传就取 theme 里的中性色（与主窗口一致）。
    """
    if not sys.platform.startswith("win"):
        return
    try:
        import ctypes
        from ctypes import byref, c_int

        from clipsync_win import theme

        attrs = (
            (33, 2),                                        # 圆角
            (34, _colorref(border or theme.LINE)),          # 边框色
            (35, _colorref(caption or theme.WINDOW_BG)),    # 标题底色 = 内容区底色
            (36, _colorref(text or theme.INK)),              # 标题文字色
        )
        hwnd = int(widget.winId())
        for attr, value in attrs:
            try:
                ctypes.windll.dwmapi.DwmSetWindowAttribute(
                    hwnd, attr, byref(c_int(value)), ctypes.sizeof(c_int))
            except Exception:
                continue
    except Exception:
        pass
