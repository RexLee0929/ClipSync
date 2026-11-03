#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把 PyInstaller 产物打成 payload.zip，供安装器内嵌。

    python tools/make_payload.py                 # artifacts/ClipSync → installer/winforms/payload.zip
    python tools/make_payload.py --src D:\\X --dst Y.zip

规则：
  * 运行期产生的个人文件（config.json / error.log / vault.json / *.log）绝不进包，
    否则会把开发者本机的设置与凭据带给用户（规范 §三.2：不勾「重置」就天然不会碰配置）。
  * 按解压后体积报告，安装位置页显示的"所需磁盘空间"才对。
  * **源码比 exe 新就拒绝打包**：否则改了代码却把旧程序打进安装包，
    装完发现"改动一个都没生效"（实测踩过 —— 只重编了 C# 安装器，客户端 exe 还是旧的）。
"""

from __future__ import annotations

import argparse
import sys
import zipfile
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent

#: 扩展名 / 文件名黑名单 —— 编译中间产物与本机运行时文件
SKIP_EXT = {".pdb", ".pyc", ".pyo", ".log"}
SKIP_NAMES = {"config.json", "settings.json", "vault.json", "vault.json.key",
              "error.log", "desktop.ini", "thumbs.db"}

#: 参与判断"是否过期"的源码目录（改这些就必须重新 PyInstaller）
SRC_DIRS = ("client",)
SRC_EXTS = {".py", ".md", ".json", ".ico", ".png", ".qss"}


def wanted(path: Path) -> bool:
    if not path.is_file():
        return False
    if path.suffix.lower() in SKIP_EXT:
        return False
    if path.name.lower() in SKIP_NAMES:
        return False
    return True


def newest_source() -> tuple[float, Path] | None:
    """返回最新源码文件的 (mtime, path)；用于判断 exe 是否过期。"""
    best: tuple[float, Path] | None = None
    for d in SRC_DIRS:
        root = ROOT / d
        if not root.is_dir():
            continue
        for p in root.rglob("*"):
            if not p.is_file() or p.suffix.lower() not in SRC_EXTS:
                continue
            if "__pycache__" in p.parts:
                continue
            m = p.stat().st_mtime
            if best is None or m > best[0]:
                best = (m, p)
    return best


def build(src: Path, dst: Path, allow_stale: bool = False) -> int:
    if not src.is_dir():
        print(f"[错误] 找不到主程序产物目录：{src}")
        print("       请先运行 build.cmd（或 python -m PyInstaller clipsync.spec）")
        return 1

    files = sorted(p for p in src.rglob("*") if wanted(p))
    if not files:
        print(f"[错误] {src} 下没有可打包的文件")
        return 1

    exe = src / "ClipSync.exe"
    if not exe.is_file():
        print(f"[错误] 缺少主程序：{exe}")
        return 1

    # 过期检查：源码比 exe 新 → 打进去的是旧程序
    newest = newest_source()
    if newest and not allow_stale and newest[0] > exe.stat().st_mtime + 1:
        from datetime import datetime

        print("[错误] 程序本体比源码旧，打进去的是旧界面/旧逻辑：")
        print(f"       最新源码 {newest[1].relative_to(ROOT)}"
              f"  {datetime.fromtimestamp(newest[0]):%m-%d %H:%M}")
        print(f"       主程序   {exe.relative_to(ROOT)}"
              f"  {datetime.fromtimestamp(exe.stat().st_mtime):%m-%d %H:%M}")
        print("       请先运行 build.cmd 重新生成程序本体，再生成安装包。")
        print("       （确要强行打包旧程序，加 --allow-stale）")
        return 1

    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.exists():
        dst.unlink()

    raw = 0
    with zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for p in files:
            # 用相对路径，安装器按目录结构还原
            z.write(p, str(p.relative_to(src)).replace("\\", "/"))
            raw += p.stat().st_size

    packed = dst.stat().st_size
    print(f"[完成] {dst}")
    print(f"       文件 {len(files)} 个")
    print(f"       解压后 {raw / 1048576:.1f} MB　压缩后 {packed / 1048576:.1f} MB"
          f"　压缩比 {100 * packed / max(raw, 1):.1f}%")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="生成安装器内嵌的 payload.zip")
    ap.add_argument("--src", default=str(ROOT / "artifacts" / "ClipSync"),
                    help="PyInstaller 产物目录（默认 artifacts/ClipSync）")
    ap.add_argument("--dst", default=str(ROOT / "installer" / "winforms" / "payload.zip"),
                    help="输出的 zip 路径")
    ap.add_argument("--allow-stale", action="store_true",
                    help="即使源码比 exe 新也照打（默认拒绝，防止打包旧程序）")
    args = ap.parse_args()
    return build(Path(args.src).resolve(), Path(args.dst).resolve(), args.allow_stale)


if __name__ == "__main__":
    raise SystemExit(main())
