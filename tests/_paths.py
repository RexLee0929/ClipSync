"""跨仓库路径：客户端仓库的测试有时要用到服务端仓库的代码。

服务端已经独立成 `../ClipSync Server`（见 DEVELOPMENT.md），客户端这边只保留
「客户端 ↔ 服务端」的联调测试。服务端仓库不在旁边时，这些测试会明确跳过，
而不是报一堆 ImportError。

查找顺序：
  1. 环境变量 CLIPSYNC_SERVER_DIR（CI 或目录名不同时用）
  2. ../ClipSync Server      （默认，两个仓库并排放）
  3. ../clipsync-server      （小写/连字符的克隆名）
  4. ./server                （老布局，兼容历史检出）
"""
from __future__ import annotations

import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def server_dir() -> str:
    """返回服务端仓库根目录；找不到返回空串。"""
    env = (os.environ.get("CLIPSYNC_SERVER_DIR") or "").strip()
    candidates = [env] if env else []
    candidates += [
        os.path.join(os.path.dirname(ROOT), "ClipSync Server"),
        os.path.join(os.path.dirname(ROOT), "clipsync-server"),
        os.path.join(ROOT, "server"),
    ]
    for path in candidates:
        if path and os.path.isdir(os.path.join(path, "clipsync")):
            return os.path.abspath(path)
    return ""


def require_server() -> str:
    """拿到服务端目录，没有就打印提示并退出（退出码 0，不算失败）。"""
    path = server_dir()
    if not path:
        print("  [跳过] 没找到服务端仓库（期望 ../ClipSync Server）")
        print("         设 CLIPSYNC_SERVER_DIR 指向它，或把两个仓库并排放。")
        raise SystemExit(0)
    return path


def server_file(*parts: str) -> str:
    """服务端仓库里的某个文件路径。"""
    path = require_server()
    return os.path.join(path, *parts)
