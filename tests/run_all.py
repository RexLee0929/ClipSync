#!/usr/bin/env python3
"""跑齐全部测试。

    python tests/run_all.py
"""

from __future__ import annotations

import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TESTS = [
    ("端到端协议（服务端 + 客户端）", "e2e_test.py"),
    ("TLS 证书锁定", "tls_pinning_test.py"),
    ("目录布局 / 启动形态 / 开机自启动", "paths_startup_test.py"),
    ("静默启动（实机跑打包产物）", "silent_start_test.py"),
    ("PC 客户端界面（offscreen）", "gui_smoke.py"),
    ("服务器配置变更 / 切换", "profile_switch_test.py"),
    ("关窗行为（驻留托盘 / 关窗即退出）", "close_quit_test.py"),
    ("单实例保护与退出互斥量生命周期", "single_instance_test.py"),
    ("程序本体设计规范", "ui_design_test.py"),
    ("跨端互操作 Python ↔ WebCrypto", "js_compat_test.py"),
]

ENV = dict(os.environ)
ENV.setdefault("QT_QPA_PLATFORM", "offscreen")
ENV.setdefault("CLIPSYNC_NO_MSGBOX", "1")

def main():
    py = sys.executable
    failed = []
    for title, name in TESTS:
        print("\n" + "=" * 62)
        print(f"▶ {title}  ({name})")
        print("=" * 62)
        r = subprocess.run([py, os.path.join(ROOT, "tests", name)], cwd=ROOT, env=ENV)
        if r.returncode != 0:
            failed.append(name)
    # 逐键离屏渲染、未知键和 Unified 素材像素闸使用 pytest 参数化用例。
    # 禁用缓存写入；素材缺失时由 pytest 明确显示 SKIP，而不是当作通过。
    print("\n" + "=" * 62)
    print("▶ 图标、版本、发布路径、数据安全与自动同步闸门")
    print("=" * 62)
    result = subprocess.run([py, "-B", "-m", "pytest", "-q", "-p", "no:cacheprovider",
                             os.path.join(ROOT, "tests", "test_icons.py"),
                             os.path.join(ROOT, "tests", "test_version_gate.py"),
                             os.path.join(ROOT, "tests", "test_build_windows_safety.py"),
                             os.path.join(ROOT, "tests", "test_release_finder.py"),
                             os.path.join(ROOT, "tests", "test_data_safety.py"),
                             os.path.join(ROOT, "tests", "test_login_safety.py"),
                             os.path.join(ROOT, "tests", "test_recovery_singleflight.py"),
                             os.path.join(ROOT, "tests", "test_auto_sync.py"),
                             os.path.join(ROOT, "tests", "test_sync_server_contract.py"),
                             os.path.join(ROOT, "tests", "test_theme.py")], cwd=ROOT, env=ENV)
    if result.returncode != 0:
        failed.append("图标 / 版本 / 发布路径 / 数据安全 / 自动同步")
    print("\n" + "=" * 62)
    if failed:
        print("以下测试未通过：" + "、".join(failed))
        return 1
    print("全部测试通过 ✅")
    return 0


if __name__ == "__main__":
    sys.exit(main())
