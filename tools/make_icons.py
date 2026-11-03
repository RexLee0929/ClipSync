#!/usr/bin/env python3
"""把品牌图标 PNG 打包成 Windows ICO（内嵌 PNG 帧）。

    python tools/make_icons.py [--out resources/clipsync.ico] [--src resources/icon]

**这里不再自己画图标**：图标是品牌资产（brand/export/ClipSync），
导出好的各档 PNG 放在 resources/icon/icon-<尺寸>.png，
本脚本只做「按尺寸取帧 → 打包 ICO」，保证 exe / 托盘 / 窗口用的都是同一枚 logo，
不会因为构建期重新画一遍而悄悄退回旧图形。

构建期工具：只在缺帧、需要缩放补帧时用 PyQt6，运行时不需要。
"""

from __future__ import annotations

import argparse
import os
import struct
import sys

#: ICO 里要有的帧（规范 §二「图标取帧」：16/24/32/48/64/128/256）
DEFAULT_SIZES = "16,24,32,48,64,128,256"


def _read_png(path: str) -> bytes:
    with open(path, "rb") as f:
        return f.read()


def _scaled_png(data: bytes, size: int) -> bytes:
    """把一张 PNG 缩到 size×size（仅在缺帧时用，需要 PyQt6）。"""
    from PyQt6.QtCore import QBuffer, QByteArray, QIODevice, Qt
    from PyQt6.QtGui import QImage, QPainter

    src = QImage()
    src.loadFromData(QByteArray(data))
    if src.isNull():
        raise SystemExit("图标帧解码失败")
    img = QImage(size, size, QImage.Format.Format_ARGB32)
    img.fill(Qt.GlobalColor.transparent)
    p = QPainter(img)
    p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.drawImage(0, 0, src.scaled(size, size, Qt.AspectRatioMode.KeepAspectRatio,
                                 Qt.TransformationMode.SmoothTransformation))
    p.end()
    ba = QByteArray()
    buf = QBuffer(ba)
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    img.save(buf, "PNG")
    buf.close()
    return bytes(ba.data())


def collect(src_dir: str, sizes) -> dict:
    """{尺寸: PNG 字节}；缺帧就用最大的一张缩下去。"""
    frames = {}
    for s in sizes:
        path = os.path.join(src_dir, f"icon-{s}.png")
        if os.path.exists(path):
            frames[s] = _read_png(path)
    if not frames:
        raise SystemExit(f"{src_dir} 下没有任何 icon-<尺寸>.png，无法打包图标")
    largest = max(frames)
    for s in sizes:
        if s not in frames:
            frames[s] = _scaled_png(frames[largest], s)
    return frames


def build_ico(pngs: dict) -> bytes:
    """把若干 PNG 打包成一个 ICO（PNG 内嵌格式，支持 256x256）。"""
    entries = []
    offset = 6 + 16 * len(pngs)
    for size, data in sorted(pngs.items(), reverse=True):
        entries.append((size, data, offset))
        offset += len(data)

    out = bytearray()
    out += struct.pack("<HHH", 0, 1, len(entries))
    for size, data, off in entries:
        w = 0 if size >= 256 else size
        out += struct.pack("<BBBBHHII", w, w, 0, 0, 1, 32, len(data), off)
    for _size, data, _off in entries:
        out += data
    return bytes(out)


def main(argv=None):
    ap = argparse.ArgumentParser(description="把 resources/icon 下的 PNG 打包成 clipsync.ico")
    ap.add_argument("--out", default=os.path.join("resources", "clipsync.ico"))
    ap.add_argument("--src", default=os.path.join("resources", "icon"),
                    help="品牌图标各档 PNG 所在目录（icon-16.png … icon-256.png）")
    ap.add_argument("--sizes", default=DEFAULT_SIZES)
    args = ap.parse_args(argv)

    sizes = [int(x) for x in args.sizes.split(",") if x.strip()]
    pngs = collect(args.src, sizes)
    for s in sizes:
        print(f"  {s}x{s}  {len(pngs[s])} 字节")

    ico = build_ico(pngs)
    os.makedirs(os.path.dirname(os.path.abspath(args.out)) or ".", exist_ok=True)
    with open(args.out, "wb") as f:
        f.write(ico)
    print(f"已生成 {args.out}（{len(ico)} 字节，{len(sizes)} 个尺寸）")

    # 同时导出一枚 256 PNG 供文档 / 非 Windows 平台使用
    png_out = os.path.splitext(args.out)[0] + "-256.png"
    with open(png_out, "wb") as f:
        f.write(pngs[max(sizes)] if max(sizes) in pngs else pngs[max(pngs)])
    print(f"已生成 {png_out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
