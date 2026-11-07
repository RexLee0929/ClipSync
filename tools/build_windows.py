#!/usr/bin/env python3
"""ClipSync Windows 一键构建：程序本体 → payload → 安装器。

    python tools/build_windows.py                # 全部构建
    python tools/build_windows.py --no-installer # 只出程序本体
    python tools/build_windows.py --venv .venv   # 复用已有虚拟环境

产物（遵循《安装器设计规范》§一）：
    artifacts\\ClipSync\\ClipSync.exe            程序本体（绿色版，可直接拷走）
    artifacts\\ClipSync-<版本>-setup.exe         安装包（唯一发布产物，不再压 zip）

安装器是自绘 WinForms 向导（installer/winforms，.NET Framework 4.8），
需要 .NET SDK 6.0+。
"""

from __future__ import annotations

import argparse
import ast
import hashlib
import json
import os
import tempfile
import shutil
import stat
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path, PureWindowsPath

ROOT = Path(__file__).resolve().parent.parent
CLIENT = ROOT / "client"
WINDOWS = CLIENT / "windows"
SPEC = WINDOWS / "clipsync.spec"
INSTALLER = ROOT / "installer" / "winforms"
CSPROJ = INSTALLER / "ClipSyncSetup.csproj"
ICON = ROOT / "resources" / "clipsync.ico"
ARTIFACTS = ROOT / "artifacts"
BUILD = ROOT / "build"

sys.path.insert(0, str(WINDOWS))
from clipsync_win.version import (  # noqa: E402
    APP_NAME, VERSION_BUILD, VERSION_MAJOR, VERSION_MINOR, VERSION_PATCH, version_string,
)


def log(msg: str):
    print(f"[build] {msg}", flush=True)


def run(cmd, cwd=None, check=True):
    log("$ " + " ".join(str(c) for c in cmd))
    r = subprocess.run([str(c) for c in cmd], cwd=str(cwd or ROOT), check=False)
    if check and r.returncode != 0:
        raise SystemExit(f"命令失败（退出码 {r.returncode}）：{' '.join(map(str, cmd))}")
    return r.returncode


# --------------------------------------------------------------------------- venv
def ensure_venv(path: Path, quiet: bool = False) -> Path:
    py = path / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    if not py.exists():
        log(f"创建虚拟环境 {path}")
        run([sys.executable, "-m", "venv", str(path)])
    log("安装/更新构建依赖")
    run([py, "-m", "pip", "install", "--disable-pip-version-check", "-q", "--upgrade", "pip"])
    run([py, "-m", "pip", "install", "--disable-pip-version-check", "-q",
         "-r", str(CLIENT / "requirements.txt"), "pyinstaller>=6.3"])
    # 构建期还需要 PyQt6 来生成图标
    run([py, "-m", "pip", "install", "--disable-pip-version-check", "-q", "PyQt6"])
    return py


# --------------------------------------------------------------------------- 版本资源
def write_version_file(dev: bool = False) -> Path:
    version_dir = BUILD / "dev" if dev else BUILD
    version_dir.mkdir(parents=True, exist_ok=True)
    p = version_dir / "file_version.txt"
    props = ET.parse(ROOT / "installer" / "version.props")
    company = props.findtext(".//Company")
    product = props.findtext(".//Product")
    copyright_text = props.findtext(".//Copyright")
    if not all((company, product, copyright_text)):
        raise SystemExit("version.props 缺少产品元数据")
    quad = f"({VERSION_MAJOR}, {VERSION_MINOR}, {VERSION_PATCH}, {VERSION_BUILD})"
    display_version = f"{version_string()} Dev" if dev else version_string()
    content = f"""VSVersionInfo(
  ffi=FixedFileInfo(
    filevers={quad},
    prodvers={quad},
    mask=0x3f,
    flags=0x0,
    OS=0x40004,
    fileType=0x1,
    subtype=0x0,
    date=(0, 0)
  ),
  kids=[
    StringFileInfo(
      [
      StringTable(
        u'080404b0',
        [StringStruct(u'CompanyName', {company!r}),
         StringStruct(u'FileDescription', {product!r}),
         StringStruct(u'FileVersion', u'{display_version}'),
         StringStruct(u'InternalName', u'{APP_NAME}'),
         StringStruct(u'LegalCopyright', {copyright_text!r}),
         StringStruct(u'OriginalFilename', u'{APP_NAME}.exe'),
         StringStruct(u'ProductName', {product!r}),
         StringStruct(u'ProductVersion', u'{version_string()}')])
      ]),
    VarFileInfo([VarStruct(u'Translation', [2052, 1200])])
  ]
)
"""
    p.write_text(content, encoding="utf-8")
    log(f"已生成版本资源 {p}")
    return p


# --------------------------------------------------------------------------- 图标
def ensure_icon(py: Path):
    """由 resources/icon 下的品牌 PNG 帧重新打包 clipsync.ico。

    图标是品牌资产（brand/export/ClipSync 导出的七档 PNG），构建期只打包、不重画 ——
    早期这里会在缺 ico 时调用 make_icons.py 现场画一枚「剪贴板 + 锁」，
    换品牌后构建出来的 exe 就悄悄退回旧图形。
    """
    src = ROOT / "resources" / "icon"
    if not src.exists():
        log(f"未找到品牌图标帧目录 {src}，沿用现有 {ICON.name}")
        return
    env = dict(os.environ)
    env.setdefault("QT_QPA_PLATFORM", "offscreen")
    subprocess.run([py, str(ROOT / "tools" / "make_icons.py"),
                    "--out", str(ICON), "--src", str(src)],
                   cwd=str(ROOT), check=True, env=env)


# --------------------------------------------------------------------------- PyInstaller
def _assert_not_running(exe: Path):
    """上一版产物还在跑时，PyInstaller 清目录会失败并甩一大段 traceback。

    先探一下 exe 能不能写：写不了就是有进程占着，给一句人话就退出。
    （跑完 tests/run_all.py 的实机用例后最常见 —— 那组测试会拉起打包产物。）
    """
    if not exe.exists():
        return
    try:
        with open(exe, "r+b"):
            pass
    except OSError:
        raise SystemExit(f"{exe} 正在被占用：先退出 ClipSync 再构建（任务管理器里结束残留进程）")


MANIFEST = ".clipsync-build-manifest.json"


def _digest(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def _is_link(path: Path) -> bool:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0) & 0x400)


def _validate_names(names):
    seen = set()
    protected = {MANIFEST, "config.json", "error.log", "clipsync.log"}
    for name in names:
        path = PureWindowsPath(name)
        if (not path.parts or path.drive or path.is_absolute() or
                any(part in (".", "..") or ":" in part or part.endswith((".", " ")) for part in path.parts) or
                path.parts[0].casefold() in protected):
            raise ValueError(f"构建清单路径无效：{name}")
        canonical = "/".join(part.casefold() for part in path.parts)
        if canonical in seen:
            raise ValueError(f"构建清单存在大小写冲突：{name}")
        seen.add(canonical)


def _legacy_build_files(dist: Path, toc: Path) -> dict[str, str]:
    if any(_is_link(p) for p in (toc, *toc.parents)):
        raise SystemExit(f"构建记录包含链接：{toc}")
    if not toc.is_file():
        return {}, []
    try:
        entries, = ast.literal_eval(toc.read_text(encoding="utf-8"))
        if not isinstance(entries, list):
            raise ValueError("构建记录格式无效")
        old = {}
        targets = []
        for name, origin, kind in entries:
            if not all(isinstance(value, str) for value in (name, origin, kind)):
                raise ValueError("构建记录格式无效")
            relative = PureWindowsPath(name)
            if relative.is_absolute() or relative.drive or not relative.parts or any(p in (".", "..") or ":" in p for p in relative.parts):
                raise ValueError("构建记录路径无效")
            if kind == "EXECUTABLE":
                if name != f"{APP_NAME}.exe":
                    raise ValueError("构建记录程序名称无效")
                target = Path(name)
            else:
                target = Path("_internal", *relative.parts)
            targets.append(target.as_posix())
            _validate_names(targets)
            dest = dist / target
            for p in (dest, *dest.parents):
                if p == dist:
                    break
                if _is_link(p):
                    raise ValueError(f"目标包含链接：{p}")
            origin_path = Path(origin)
            if dest.is_file() and origin_path.is_file() and _digest(dest) == _digest(origin_path):
                old[target.as_posix()] = _digest(dest)
        return old, targets
    except (OSError, ValueError, TypeError, SyntaxError) as exc:
        raise SystemExit(f"无法核验旧构建记录：{exc}")


def _publish_build(source: Path, dist: Path, dev: bool = False):
    """仅替换清单中内容未改变的文件，不删除旧文件或用户目录。"""
    files = {}
    for path in source.rglob("*"):
        if _is_link(path):
            raise SystemExit(f"构建产物包含链接：{path}")
        if path.is_file():
            files[path.relative_to(source).as_posix()] = _digest(path)
    try:
        _validate_names(files)
    except ValueError as exc:
        raise SystemExit(str(exc))
    (source / MANIFEST).write_text(json.dumps(files, sort_keys=True), encoding="utf-8")
    if _is_link(dist) or (dist.exists() and not dist.is_dir()):
        raise SystemExit(f"目标不是普通目录：{dist}")
    if not dist.exists():
        os.rename(source, dist)
        return
    manifest = dist / MANIFEST
    old = {}
    if manifest.exists() or manifest.is_symlink():
        if manifest.is_symlink() or not manifest.is_file():
            raise SystemExit(f"清单不是普通文件：{manifest}")
        try:
            old = json.loads(manifest.read_text(encoding="utf-8"))
            if not isinstance(old, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in old.items()):
                raise ValueError("清单格式无效")
            _validate_names(old)
            old_names = list(old)
        except (OSError, ValueError) as exc:
            raise SystemExit(f"无法读取构建清单：{exc}")
    else:
        old, old_names = ({}, []) if dev else _legacy_build_files(dist, BUILD / "pyi" / "clipsync" / "COLLECT-00.toc")
    new_names = {name.casefold() for name in files}
    for name in old_names:
        path = dist / name
        if name.casefold() not in new_names and path.suffix.casefold() in {".dll", ".pyd"}:
            for item in (path, *path.parents):
                if item == dist:
                    break
                if _is_link(item):
                    raise SystemExit(f"旧依赖包含链接：{item}")
            if path.exists():
                raise SystemExit(f"旧构建依赖可能影响新版本，拒绝发布：{path}；请手动检查并备份")
    _assert_not_running(dist / f"{APP_NAME}.exe")
    names = list(files) + [MANIFEST]
    for name in names:
        dest = dist / name
        for p in (dest, *dest.parents):
            if p == dist:
                break
            if _is_link(p):
                raise SystemExit(f"目标包含链接：{p}")
        if dest.exists():
            if not dest.is_file():
                raise SystemExit(f"目标文件被目录占用：{dest}")
            if name != MANIFEST and (name not in old or _digest(dest) != old[name]):
                raise SystemExit(f"目标文件不属于未修改的构建产物，拒绝覆盖：{dest}")
            _assert_not_running(dest)
        for parent in dest.parents:
            if parent == dist:
                break
            if parent.exists() and not parent.is_dir():
                raise SystemExit(f"目标路径被文件占用：{parent}")

    # 不创建任何备份：上面的预检已逐个确认目标要么不存在、要么正是未被修改的
    # 旧构建产物，因此直接逐文件原子替换（os.replace 覆盖同目录目标）即可。
    # 中途失败时不再回滚、也不留备份目录——只如实报错，由人决定下一步。
    for name in names:
        dest = dist / name
        missing = []
        parent = dest.parent
        while parent != dist and not parent.exists():
            missing.append(parent)
            parent = parent.parent
        for directory in reversed(missing):
            directory.mkdir()
        os.replace(source / name, dest)


def build_exe(py: Path, clean: bool, dev: bool = False):
    dist = ARTIFACTS / (f"{APP_NAME}-Dev" if dev else APP_NAME)
    _assert_not_running(dist / f"{APP_NAME}.exe")
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".clipsync-build-", dir=ARTIFACTS) as tmp:
        root = Path(tmp)
        cmd = [py, "-m", "PyInstaller", str(SPEC), "--noconfirm", "--distpath", str(root / "dist"),
               "--workpath", str(root / "work")]
        if clean:
            cmd.append("--clean")
        env = dict(os.environ)
        env.pop("CLIPSYNC_BUILD_DEV", None)
        if dev:
            env["CLIPSYNC_BUILD_DEV"] = "1"
        log("$ " + " ".join(str(c) for c in cmd))
        subprocess.run([str(c) for c in cmd], cwd=str(ROOT), check=True, env=env)
        source = root / "dist" / APP_NAME
        if not (source / f"{APP_NAME}.exe").is_file():
            raise SystemExit(f"未找到产物：{source / (APP_NAME + '.exe')}")
        _publish_build(source, dist, dev)
    exe = dist / f"{APP_NAME}.exe"
    log(f"程序本体：{exe}（{exe.stat().st_size / 1048576:.1f} MB）")
    return exe


# --------------------------------------------------------------------------- payload
def build_payload(py: Path):
    run([py, str(ROOT / "tools" / "make_payload.py")])


# --------------------------------------------------------------------------- 安装器
def find_dotnet() -> Path | None:
    exe = shutil.which("dotnet")
    if exe:
        return Path(exe)
    for base in (os.environ.get("ProgramFiles", ""), os.environ.get("LOCALAPPDATA", "")):
        if not base:
            continue
        p = Path(base) / "dotnet" / "dotnet.exe"
        if p.exists():
            return p
    return None


def build_installer() -> Path | None:
    dotnet = find_dotnet()
    if not dotnet:
        raise SystemExit("未找到 .NET SDK（dotnet），无法生成安装器")

    run([dotnet, "build", str(CSPROJ), "-c", "Release", "-v", "minimal"])
    built = INSTALLER / "bin" / "Release" / "net48" / "ClipSync-Setup.exe"
    if not built.exists():
        raise SystemExit("安装器未生成，请检查 dotnet build 输出")

    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    # 文件名必须带版本号（规范 §一），不允许裸 setup.exe
    out = ARTIFACTS / f"{APP_NAME}-{version_string()}-setup.exe"
    shutil.copy2(built, out)
    log(f"安装包：{out}（{out.stat().st_size / 1048576:.1f} MB）")
    return out


def main():
    ap = argparse.ArgumentParser(description="构建 ClipSync Windows 客户端与安装包")
    ap.add_argument("--venv", default=str(ROOT / ".build-venv"), help="构建用虚拟环境目录")
    ap.add_argument("--no-installer", action="store_true", help="不生成安装包")
    ap.add_argument("--clean", action="store_true", help="PyInstaller 清理缓存后重新构建")
    ap.add_argument("--dev", action="store_true", help="生成独立隔离的 Dev 绿色版（不生成安装器）")
    ap.add_argument("--skip-build", action="store_true", help="只做检查，不实际打包")
    args = ap.parse_args()

    log(f"ClipSync {version_string()}  项目根目录 {ROOT}")
    check = ROOT / "tools" / "check_version.py"
    run([sys.executable, str(check), "--stage", "source"])
    if args.skip_build:
        log("检查模式：跳过打包")
        return 0

    if args.dev:
        py = Path(args.venv) / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        if not py.is_file():
            raise SystemExit(f"未找到已有构建环境：{py}")
    else:
        py = ensure_venv(Path(args.venv))
        ensure_icon(py)
    build_exe(py, args.clean, args.dev)
    if not args.dev:
        run([py, str(check), "--stage", "exe"])
    if not args.dev and not args.no_installer:
        build_payload(py)
        build_installer()
        run([py, str(check), "--stage", "installer"])

    log("完成。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
