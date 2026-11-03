"""从图标素材重出 `clipsync_win/icons.py` 里的 TABLE 段（《图标规范》§十：不手改路径）。

素材唯一来源：`icons/Unified/svg/`（24×24 栅格、currentColor、笔宽 1.4、圆角 2.4）。
**键集合取自 icons.py 当前的 TABLE**——本脚本只刷新几何，不增删键。
要新增一个图标：先在 TABLE 里加一条空的 `"new-key": (),`，再跑本脚本。

用法（在 ClipSync 目录下）：
    python tools/gen_icons.py
    python tools/gen_icons.py --svg ../../icons/Unified/svg \
                              --tools ../../规范/tools/icon_tools.py

`--tools` 指向《图标规范》配套的只读工具 `icon_tools.py`：
rect / circle / line 转 path、实心标记都由它算（系数 0.5523 的贝塞尔近似），
不要在这里另写一份转换逻辑。
"""

from __future__ import annotations

import argparse
import ast
import importlib.util
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ICONS_PY = os.path.join(ROOT, "client", "windows", "clipsync_win", "icons.py")


def load_tool(path: str):
    """按文件路径加载 icon_tools.py（它不在 sys.path 里）。"""
    spec = importlib.util.spec_from_file_location("icon_tools", path)
    if spec is None or spec.loader is None:
        raise SystemExit(f"读不了图标工具：{path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def table_keys(src: str):
    """从 icons.py 读出 TABLE 的键（顺序保留），不做几何解析。"""
    tree = ast.parse(src)
    for node in tree.body:
        # TABLE 带类型注解（AnnAssign），不带注解时是 Assign，两种都要认
        target = getattr(node, "target", None)
        if isinstance(node, ast.Assign):
            target = next((t for t in node.targets if getattr(t, "id", "") == "TABLE"), None)
        if getattr(target, "id", None) == "TABLE":
            value = ast.literal_eval(node.value)
            return list(value.keys()), node.lineno, node.end_lineno
    raise SystemExit("icons.py 里找不到 TABLE = {…}")


def main():
    ap = argparse.ArgumentParser(description="重出图标路径表")
    ap.add_argument("--svg", default=os.path.join(ROOT, "..", "icons", "Unified", "svg"))
    ap.add_argument("--tools", default=os.path.join(ROOT, "..", "..", "规范", "tools",
                                                    "icon_tools.py"))
    ap.add_argument("--check", action="store_true", help="只比对，不写文件")
    a = ap.parse_args()

    svg_dir = os.path.abspath(a.svg)
    tool = load_tool(os.path.abspath(a.tools))
    # newline="" 保留原行尾：默认的通用换行会把 CRLF 读成 LF，写回时整文件翻转
    src = open(ICONS_PY, encoding="utf-8", newline="").read()
    keys, first, last = table_keys(src)

    lines = ['TABLE: Dict[str, Tuple[Tuple[str, bool], ...]] = {']
    missing, total = [], 0
    for key in keys:
        path = os.path.join(svg_dir, key + ".svg")
        if not os.path.exists(path):
            missing.append(key)
            continue
        _, body = tool.read_svg(path)
        parts = tool.body_to_parts(body)
        total += len(parts)
        inner = ",\n        ".join(
            '("%s", %s)' % (d, "True" if filled else "False") for d, filled in parts)
        lines.append('    "%s": (\n        %s,\n    ),' % (key, inner))
    lines.append("}")
    block = "\n".join(lines)

    if missing:
        print("素材里缺这些键（TABLE 里要删掉或补素材）：")
        for k in missing:
            print("  -", k)
        return 1
    print(f"{len(keys)} 个键 / {total} 条路径  ← {svg_dir}")

    # 行尾跟着原文件走（仓库里是 CRLF，别因为生成一次就整文件换行符翻转）
    nl = "\r\n" if "\r\n" in src else "\n"
    new = nl.join(src.splitlines()[:first - 1] + block.splitlines()
                  + src.splitlines()[last:]) + nl
    if a.check:
        print("一致" if new == src else "不一致：素材或 TABLE 有改动，跑一次不带 --check")
        return 0 if new == src else 1
    open(ICONS_PY, "w", encoding="utf-8", newline="").write(new)
    print("已写入", ICONS_PY)
    return 0 if not missing else 1


if __name__ == "__main__":
    sys.exit(main())
