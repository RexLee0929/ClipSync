"""把编辑区内容同步到发布区（目标路径可配置），不做任何 git 操作。

按《分区规范》§四实现：**白名单是唯一实现**，硬编码在下面三组常量里。

    python tools/sync_to_code.py                  # 预演（默认）
    python tools/sync_to_code.py --apply          # 落盘
    python tools/sync_to_code.py --apply --prune  # 同时删除发布区里多余的文件
    python tools/sync_to_code.py --dest <发布区路径>

要点：

* 编辑区只贡献白名单命中的文件（`SOURCE_FILES` + `SOURCE_DIRS`，再排掉
  `SKIP_PARTS` / `SKIP_NAMES` / `SKIP_SUFFIX` / 任何 `_` 开头的路径）。
* 发布区照实全收（只跳过 `.git` 与同步状态文件），发现越界内容。
* 缺少同步基线时，必须显式 `--adopt-baseline`；已有文件除同步脚本自身外必须一致。
  有基线后目标文件被外部修改即停止，不覆盖或删除。
  按用户要求**不创建任何备份**：覆盖/删除前已逐文件核对哈希，确认发布区未被外部改过。
* 新增一类文件要进发布区 → 加进 `SOURCE_FILES` / `SOURCE_DIRS` →
  先跑预演确认它出现在计划里，再 `--apply`。漏加的表现是
  **永远同步不过去，且不报错**。

ClipSync 的目录与 .NET 系（cc/oai 的 src/）不同，是 Python 工程：
`client/`（客户端与协议核心）、`installer/`（WinForms 安装器 + version.props）、
`resources/`（品牌图标 + ABOUT.md，编译与运行都要）、`tools/`、`tests/`、`docs/`
（README / DEVELOPMENT 有链接，别人 clone 缺它读不懂）。

产物不进发布区：安装包在编辑区 `artifacts/`，由工具区 `release.py` 直接
上传为 Release 资产。中间物（`build/`、`dist/`、`__pycache__/`、`*.spec.bak`）
留在编辑区。
"""

from __future__ import annotations

import argparse
import filecmp
import hashlib
import json
import os
import shutil

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# 命令行 --dest 优先，其次环境变量；默认按编辑区所在盘定位发布区。
DEFAULT_DEST = os.environ.get("CLIPSYNC_PUBLISH_DIR") or os.path.join(
    os.path.splitdrive(ROOT)[0] + os.sep, "Code", os.path.basename(ROOT))
STATE_NAME = ".sync-state.json"

# ---------------------------------------------------------------- 白名单
#: 根目录下允许进发布区的文件（规范 §四「根文件」；按本工程实际结构定制）
#: 注意：CHANGELOG.md 目前编辑区还没有，先列在这里——一旦补上会自动同步。
SOURCE_FILES = {
    "README.md", "CHANGELOG.md", "DEVELOPMENT.md", "LICENSE", ".gitignore",
    ".gitattributes", "build.cmd", "build-installer.cmd",
}

#: 允许进发布区的目录（规范 §四「目录」；本工程实际结构）；
#:   releases/ 放每个版本的 GitHub Release 正文 vX.Y.Z.md。
#:   docs/     README / DEVELOPMENT 有链接，别人 clone 缺它读不懂 → 进。
#:   resources/ 品牌图标 + ABOUT.md：编译与运行都要，能由源码重建的只有 icon/ 中的档位图，
#:             但它们是随包资产、不是构建中间物，且缺了 build 就直接失败 → 进。
SOURCE_DIRS = ["client", "installer", "resources", "docs", "tools", "tests", "releases"]

#: 路径里出现这些片段就跳过（任何层级）—— 编译中间物、产物、同步记账
SKIP_PARTS = {"bin", "obj", ".vs", ".venv", ".build-venv", "venv", "node_modules",
              "build", "dist", "artifacts", "__pycache__",
              ".pytest_cache", ".mypy_cache", ".ruff_cache",
              ".idea", ".vscode", "_shots", ".git"}

#: 文件名前缀黑名单 —— 只挡真·临时物（截图 / 一次性探测脚本）。
#: 注意 **不能**用"任何 _ 开头"：`__init__.py` 是包标记文件，必须进仓库。
SKIP_PREFIX = ("_", "~$", ".clipsync-write-probe-")

#: 文件名黑名单 —— 运行产物、构建中间物、同步工具的记账文件
SKIP_NAMES = {".DS_Store", "Thumbs.db", "desktop.ini", "payload.zip",
              "config.json", "error.log", "selftest.json", "selftest-window.png",
              "vault.json", "vault.json.key", "settings.json",
              ".sync-state.json"}

#: 后缀黑名单 —— 中间物 / 日志 / 调试符号 / IDE 工程文件 / 密钥
SKIP_SUFFIX = (".pyc", ".pyo", ".log", ".cache", ".suo", ".user", ".pdb",
               ".exe", ".dll", ".pyd", ".key", ".pem", ".db", ".db-wal",
               ".db-shm", ".spec.bak")

#: `_` 开头规则的白名单例外（相对路径）。
#: 规范 §四 的「任何 `_` 开头的路径」挡的是截图与临时物；但下面这两个是
#: **被发布出去的测试直接 import 的公共辅助模块**（`from _paths import …`），
#: 少了它们，clone 下来 `python tests/run_all.py` 当场失败 —— 正对上 §四 三问
#: 第 3 问「别人 clone 下来，没有它就编译不了或者读不懂吗」。故显式放行。
ALLOW_UNDERSCORE = {"tests/_paths.py", "tests/_fake_registry.py"}

#: 推送前置密钥检查（规范 §六）：发布区出现这些直接拒，先从编辑区移除
SECRET_NAMES = {"private.json", "vault.json", "vault.json.key", "settings.json"}
SECRET_SUFFIX = (".pem", ".key")

#: 发布区里要**保留**的顶层目录（仓库，不属于同步内容）
PUB_KEEP_TOP = {".git"}


def _skip_name(name: str) -> bool:
    """真·临时物才挡：`_uitest_*.py` 这类；`__init__.py` 不挡。"""
    if name in SKIP_NAMES or name.lower().endswith(SKIP_SUFFIX):
        return True
    for pre in SKIP_PREFIX:
        if name.startswith(pre) and name != "__init__.py":
            return True
    return False


def collect_edit(base: str) -> dict[str, str]:
    """按白名单收集编辑区要同步的文件 → {相对路径: 绝对路径}。"""
    out: dict[str, str] = {}

    for name in sorted(SOURCE_FILES):                      # 根白名单文件
        full = os.path.join(base, name)
        if os.path.isfile(full):
            out[name] = full

    for sub in SOURCE_DIRS:                                # 白名单目录
        start = os.path.join(base, sub)
        if not os.path.isdir(start):
            continue
        for dirpath, dirnames, filenames in os.walk(start):
            dirnames[:] = [d for d in dirnames
                           if d not in SKIP_PARTS and not d.startswith("_")]
            for name in filenames:
                full = os.path.join(dirpath, name)
                rel = os.path.relpath(full, base).replace("\\", "/")
                if rel in ALLOW_UNDERSCORE:            # 被测试 import 的公共辅助模块
                    out[rel] = full
                    continue
                if _skip_name(name):
                    continue
                out[rel] = full
    return out


def collect_pub(base: str) -> dict[str, str]:
    """照实收集发布区文件（只跳过 .git），用于发现越界内容。"""
    out: dict[str, str] = {}
    for dirpath, dirnames, filenames in os.walk(base):
        dirnames[:] = [d for d in dirnames if d not in PUB_KEEP_TOP]
        for name in filenames:
            full = os.path.join(dirpath, name)
            rel = os.path.relpath(full, base).replace("\\", "/")
            if rel == STATE_NAME:
                continue
            out[rel] = full
    return out


def file_hash(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def read_state(base: str):
    path = os.path.join(base, STATE_NAME)
    if not os.path.exists(path):
        return None
    with open(path, encoding="utf-8") as stream:
        state = json.load(stream)
    if not isinstance(state, dict) or state.get("version") != 1 or not isinstance(state.get("files"), dict):
        raise ValueError("同步状态文件格式无效")
    return state["files"]


def save_state(base: str, files: dict[str, str]):
    path = os.path.join(base, STATE_NAME)
    temp = path + ".tmp"
    with open(temp, "w", encoding="utf-8", newline="\n") as stream:
        json.dump({"version": 1, "files": files}, stream, ensure_ascii=False, indent=2, sort_keys=True)
        stream.write("\n")
    os.replace(temp, path)


def secret_hits(paths) -> list[str]:
    """发布区里出现密钥类文件即返回（规范 §六：推送前置直接拒）。"""
    hits = []
    for rel in paths:
        name = os.path.basename(rel).lower()
        if name in SECRET_NAMES or name.endswith(SECRET_SUFFIX):
            hits.append(rel)
    return sorted(hits)


def prune_empty_dirs(root: str) -> int:
    """删掉发布区里的空目录（prune 之后残留的目录壳）。"""
    removed = 0
    for dirpath, dirnames, filenames in os.walk(root, topdown=False):
        if os.path.abspath(dirpath) == os.path.abspath(root):
            continue
        if os.path.basename(dirpath) in PUB_KEEP_TOP:
            continue
        try:
            if not os.listdir(dirpath):
                os.rmdir(dirpath)
                removed += 1
        except OSError:
            pass
    return removed


def main() -> int:
    parser = argparse.ArgumentParser(description="同步编辑区到发布区（白名单制）")
    parser.add_argument("--dest", default=DEFAULT_DEST)
    parser.add_argument("--apply", action="store_true", help="真正写入（默认只预演）")
    parser.add_argument("--prune", action="store_true", help="备份后删除发布区里多余的文件")
    parser.add_argument("--adopt-baseline", action="store_true", help="无基线时仅允许同步脚本自身有差异并建立基线")
    args = parser.parse_args()

    if not os.path.isdir(args.dest):
        print(f"发布区不存在：{args.dest}")
        print("先手动创建该目录（或确认路径），再重新运行。")
        return 1

    src = collect_edit(ROOT)
    dst = collect_pub(args.dest)

    # 推送前置密钥检查：编辑区里若混进密钥，直接停（规范 §六）
    src_secrets = secret_hits(src) + secret_hits(dst)
    if src_secrets:
        print("拒绝：发现密钥类文件，先从编辑区移除再同步：")
        for rel in src_secrets:
            print(f"  ! {rel}")
        return 2

    new = sorted(set(src) - set(dst))
    same, changed = [], []
    for rel in sorted(set(src) & set(dst)):
        if filecmp.cmp(src[rel], dst[rel], shallow=False):
            same.append(rel)
        else:
            changed.append(rel)
    extra = sorted(set(dst) - set(src))

    print(f"源（编辑区）：{ROOT}")
    print(f"目标（发布区）：{args.dest}")
    print(f"白名单命中 {len(src)} 个文件")
    print(f"新增 {len(new)}　更新 {len(changed)}　相同 {len(same)}"
          f"　发布区多余 {len(extra)}")
    for title, items in (("+ 新增", new), ("~ 更新", changed)):
        for rel in items:
            print(f"  {title}  {rel}")
    if extra:
        # 越界内容通常成片出现，按顶层目录归类显示，避免刷屏
        groups: dict[str, int] = {}
        for rel in extra:
            groups.setdefault(rel.split("/")[0], 0)
            groups[rel.split("/")[0]] += 1
        print("  发布区多余（发布区有、编辑区白名单里没有）：")
        for top, cnt in sorted(groups.items()):
            print(f"    - {top}/ …… {cnt} 个文件")
    if args.prune:
        if not extra:
            print("  没有要删除的文件。")
    elif extra:
        print("  （加 --prune 才会删除这些多余文件）")

    try:
        state = read_state(args.dest)
    except (OSError, ValueError) as exc:
        print(f"拒绝：同步基线不可读取：{exc}")
        return 2
    if state is None and dst:
        if set(changed) - {"tools/sync_to_code.py"} or extra or not args.adopt_baseline:
            print("拒绝：发布区已有文件但没有可用基线；核对内容后，仅同步脚本自身有差异且无多余文件时可 --adopt-baseline。")
            return 2
    if state is not None:
        conflicts = []
        # 对所有已跟踪文件检查目标哈希，包括碰巧与当前源文件相同的情况。
        for rel in sorted(set(state) & set(dst)):
            if file_hash(dst[rel]) != state[rel]:
                conflicts.append(rel)
        for rel in changed:
            if rel not in state:
                conflicts.append(rel)
        for rel in extra if args.prune else []:
            if rel not in state or file_hash(dst[rel]) != state[rel]:
                conflicts.append(rel)
        for rel in sorted(set(state) - set(dst)):
            conflicts.append(rel + "（发布区文件被删除）")
        if conflicts:
            print("拒绝：发布区文件与上次同步基线不一致，请先核对：")
            for rel in conflicts:
                print(f"  ! {rel}")
            return 2

    if not args.apply:
        print("\n预演结束，未写入任何文件。确认无误后加 --apply。")
        return 0

    # 不创建任何备份：覆盖/删除前已在上文逐文件核对哈希并确认发布区未被外部改过，
    # 因此直接写盘即可（规范 §六 的「写前备份」按用户要求取消）。
    for rel in new + changed:
        target = os.path.join(args.dest, rel)
        os.makedirs(os.path.dirname(target), exist_ok=True)
        shutil.copy2(src[rel], target)

    removed = failed = 0
    if args.prune:
        for rel in extra:
            target = os.path.join(args.dest, rel)
            try:
                os.remove(target)
                removed += 1
            except OSError as exc:
                failed += 1
                print(f"  删除失败 {rel}: {exc}")
        prune_empty_dirs(args.dest)

    print(f"\n已写入 {len(new) + len(changed)} 个文件"
          + (f"，已删除 {removed} 个多余文件" if args.prune else "")
          + (f"，{failed} 个删除失败" if failed else "") + "。")
    if failed:
        print("同步未完成，未更新基线；请检查发布区。")
        return 1
    # 未删除的额外文件保留原基线，不把外部文件纳入受信集合。
    updated = dict(state or {})
    for rel in src:
        updated[rel] = file_hash(os.path.join(args.dest, rel))
    if args.prune:
        for rel in extra:
            updated.pop(rel, None)
    save_state(args.dest, updated)
    print("同步基线已更新；git 操作请在你自己的发布工作空间里进行。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())