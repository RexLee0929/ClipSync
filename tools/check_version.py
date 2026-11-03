#!/usr/bin/env python3
"""检查版本单源及指定构建阶段的根目录产物。"""
from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "client" / "windows"))
from clipsync_win.version import version_string  # noqa: E402


def props_version(path: Path) -> str:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return ""
    match = re.search(r"<Version>\s*(\d+\.\d+\.\d+)\s*</Version>", text)
    return match.group(1) if match else ""


def pe_version(exe: Path) -> str:
    env = dict(os.environ, CLIPSYNC_VERSION_CHECK_EXE=str(exe))
    try:
        result = subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             "(Get-Item -LiteralPath $env:CLIPSYNC_VERSION_CHECK_EXE).VersionInfo.ProductVersion"],
            capture_output=True, text=True, timeout=60, env=env, check=True)
        return result.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage", choices=("source", "exe", "installer"), default="source")
    args = parser.parse_args()
    expected = props_version(ROOT / "installer" / "version.props")
    errors = []
    if not expected or expected == "0.0.0" or expected != version_string():
        errors.append("版本源无效或与运行时版本不一致")
    if args.stage in ("exe", "installer"):
        exe = ROOT / "artifacts" / "ClipSync" / "ClipSync.exe"
        bundled = exe.parent / "_internal" / "version.props"
        if not exe.is_file() or pe_version(exe) != expected:
            errors.append("程序不存在或 PE 产品版本不一致")
        if props_version(bundled) != expected:
            errors.append("程序随包版本文件缺失或不一致")
    if args.stage == "installer":
        installer = ROOT / "artifacts" / f"ClipSync-{expected}-setup.exe"
        if not installer.is_file() or pe_version(installer) != expected:
            errors.append("安装包不存在或 PE 产品版本不一致")
    if errors:
        for error in errors:
            print(f"FAIL: {error}")
        return 1
    print(f"版本一致：{expected}（{args.stage}）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
