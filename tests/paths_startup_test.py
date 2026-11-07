"""目录布局、启动形态、开机自启动的单元测试（不需要显示器）。

    .venv/Scripts/python.exe tests/paths_startup_test.py

全部在临时目录及进程内模拟注册表中进行，不会访问用户真实配置或注册表。
"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "client"))
sys.path.insert(0, os.path.join(ROOT, "client", "windows"))

_TMP = tempfile.mkdtemp(prefix="clipsync-paths-")
os.environ["CLIPSYNC_CONFIG_DIR"] = os.path.join(_TMP, "install-config")
os.environ["CLIPSYNC_DATA_DIR"] = os.path.join(_TMP, "default-data")

from clipsync_win import paths, registry  # noqa: E402
from clipsync_win.config import START_MODES, Settings  # noqa: E402
from clipsync_win.version import version_string  # noqa: E402
from _fake_registry import install as install_fake_registry  # noqa: E402

install_fake_registry()

PASS, FAIL = [], []


def check(cond, msg):
    (PASS if cond else FAIL).append(msg)
    print(("  [OK]   " if cond else "  [FAIL] ") + msg)


def main():
    print("\n[A] 路径解析：配置随安装目录，数据可自定义")
    d = paths.describe()
    check(os.path.isdir(d["config"]), f"配置目录已创建：{d['config']}")
    check(paths.settings_file().endswith("config.json"), "配置文件为 exe 同目录的 config.json（规范 §十）")
    check(os.path.dirname(paths.settings_file()) == paths.config_dir(), "配置文件位于配置目录（安装目录）")
    check(paths.is_portable_config() or d["config"] == os.environ["CLIPSYNC_CONFIG_DIR"],
          "配置优先放在安装目录（不可写时回落）")
    check(d["data_root"] == os.path.abspath(os.environ["CLIPSYNC_DATA_DIR"]), "默认数据目录可被环境变量覆盖")
    for key in ("storage", "logs", "cache", "temp"):
        check(os.path.isdir(d[key]), f"{key} 目录已建立")
        root = d["data_root"] if key == "logs" else d["config"]
        check(os.path.commonpath([os.path.normcase(d[key]), os.path.normcase(root)]) == os.path.normcase(root),
              f"{key} 位于预期目录之下")

    print("\n[B] 自定义数据目录（设置里可改）")
    custom = os.path.join(_TMP, "D盘数据")
    paths.set_data_root(custom)
    check(paths.data_root() == os.path.abspath(custom), "set_data_root 生效")
    check(paths.is_custom_data_root(), "能识别为自定义目录")
    check(paths.vault_file().startswith(os.path.abspath(custom)), "凭据文件跟着数据目录走")
    check(paths.log_dir().startswith(os.path.abspath(custom)), "日志目录跟着数据目录走")
    check(paths.storage_dir() == os.path.join(paths.config_dir(), "Storage"), "保存目录位于配置目录的 Storage")
    check(paths.cache_dir() == os.path.join(paths.config_dir(), "Cache"), "缓存目录位于配置目录的 Cache")
    check(paths.temp_dir() == os.path.join(paths.cache_dir(), "temp"), "临时目录位于 Cache 下")
    legacy_temp = os.path.join(custom, "temp")
    os.makedirs(legacy_temp, exist_ok=True)
    legacy_file = os.path.join(legacy_temp, "existing.bin")
    with open(legacy_file, "wb") as f:
        f.write(b"existing")
    paths.ensure_layout()
    with open(legacy_file, "rb") as f:
        check(f.read() == b"existing", "旧临时文件保留且不迁移")
    check(paths.is_dir_writable(custom), "自定义目录可写")

    # 搬运凭据
    old_root = os.path.abspath(os.environ["CLIPSYNC_DATA_DIR"])
    paths.set_data_root("")
    os.makedirs(old_root, exist_ok=True)
    with open(os.path.join(old_root, "vault.json"), "w", encoding="utf-8") as f:
        f.write('{"dpapi":"x"}')
    moved = paths.move_dir_contents(old_root, custom, ["vault.json", "vault.json.key"])
    check("vault.json" in moved, "切换目录时搬运了凭据文件")
    check(os.path.exists(os.path.join(custom, "vault.json")), "凭据已落到新目录")
    check(os.path.exists(os.path.join(old_root, "vault.json")), "旧目录里的凭据保留备份")

    paths.set_data_root("")
    check(paths.data_root() == old_root, "空串恢复默认数据目录")

    print("\n[C] 启动形态与开机启动命令行")
    s = Settings()
    check(s.start_mode in START_MODES, f"默认启动形态合法：{s.start_mode}")
    s.start_mode = "silent"
    check(s.autostart_flags() == "--silent", "静默启动参数")
    s.start_mode = "tray"
    check(s.autostart_flags() == "--minimized", "托盘启动参数")
    s.start_mode = "window"
    check(s.autostart_flags() == "", "显示窗口时不带参数")
    s.start_mode = "不存在的值"
    # load 时才校验，这里手动模拟
    s2 = Settings()
    s2.start_mode = "silent"

    target = registry.autostart_target("--silent")
    check("--silent" in target, f"开机启动命令行带 --silent：{target}")
    check(target.count('"') >= 2, "路径被引号包裹（能容纳空格路径）")
    check("pythonw.exe" in target or target.lower().startswith('"') and "clipsync.exe" in target.lower(),
          "源码运行用 pythonw，打包运行直接调 exe")

    print("\n[D] 设置持久化：start_mode / storage_root")
    cfg = os.path.join(_TMP, "persist", "config.json")
    s3 = Settings()
    s3.start_mode = "tray"
    s3.storage_root = custom
    s3.start_with_windows = True
    s3.minimize_to_tray = False
    s3.save(cfg)
    back = Settings.load(cfg)
    check(back.start_mode == "tray", "start_mode 已持久化")
    check(back.storage_root == custom, "storage_root 已持久化")
    check(back.start_with_windows is True, "开机自启动开关已持久化")
    check(back.minimize_to_tray is False, "关闭到托盘开关已持久化")
    check(paths.data_root() == os.path.abspath(custom), "load 后数据目录已自动应用")

    # 非法 start_mode 回落
    import json

    with open(cfg, "r", encoding="utf-8") as f:
        raw = json.load(f)
    raw["start_mode"] = "乱填的"
    with open(cfg, "w", encoding="utf-8") as f:
        json.dump(raw, f)
    back2 = Settings.load(cfg)
    check(back2.start_mode == "silent", "非法 start_mode 自动回落到 silent")

    # 老配置（没有新字段）也能读
    old = {"profiles": [], "active": 0, "auto_upload": True}
    with open(cfg, "w", encoding="utf-8") as f:
        json.dump(old, f)
    back3 = Settings.load(cfg)
    check(back3.start_mode == "silent" and back3.storage_root == "", "旧版配置向后兼容")

    print("\n[D2] 损坏配置保留原文件，可纠正字段安全退化")
    corrupt = [
        ("null", "顶层是 null"),
        ("[]", "顶层是数组"),
        ("123", "顶层是数字"),
        ('"hello"', "顶层是字符串"),
        ('{"profiles": "x"}', "profiles 不是数组"),
        ('{"profiles": [1, 2]}', "profiles 元素不是对象"),
        ('{"active": "x"}', "active 不是整数"),
        ('{"active": 999}', "active 越界"),
        ('{"auto_upload": "yes"}', "布尔字段写成字符串"),
        ('{"history_limit": "zz"}', "整数字段写成非数字串"),
    ]
    for content, label in corrupt:
        bad_cfg = os.path.join(_TMP, "corrupt", "config.json")
        os.makedirs(os.path.dirname(bad_cfg), exist_ok=True)
        with open(bad_cfg, "w", encoding="utf-8") as f:
            f.write(content)
        if label in ("顶层是 null", "顶层是数组", "顶层是数字", "顶层是字符串", "profiles 不是数组", "profiles 元素不是对象"):
            try:
                Settings.load(bad_cfg)
                check(False, f"{label} → 应报告错误")
            except ValueError as e:
                with open(bad_cfg, encoding="utf-8") as f:
                    check(f.read() == content and bool(str(e)), f"{label} → 报错且原文件保留")
            continue
        try:
            cs = Settings.load(bad_cfg)
            # 关键字段必须可用，且能原样回写再读回
            cs.save(bad_cfg)
            again = Settings.load(bad_cfg)
            ok = (len(again.profiles) >= 1 and isinstance(again.active, int)
                  and 0 <= again.active < len(again.profiles)
                  and isinstance(again.history_limit, int))
            check(ok, f"{label} → 安全退化（profiles={len(again.profiles)} active={again.active}）")
        except Exception as e:  # noqa: BLE001
            check(False, f"{label} → 不应抛异常，实际 {type(e).__name__}: {e}")
    paths.set_data_root("")

    print("\n[E] 开机自启动：读写模拟注册表")
    if not sys.platform.startswith("win"):
        print("  [SKIP] 非 Windows，跳过注册表测试")
    else:
        check(registry.set_autostart(True, "--silent"), "写入模拟注册表成功")
        check(registry.is_autostart_enabled(), "写入后状态为已启用")
        cmd = registry.autostart_command()
        check("--silent" in cmd, f"注册表命令行带 --silent：{cmd}")
        check(cmd == registry.autostart_target("--silent"), "注册表命令行与期望值一致")
        check(registry.sync_autostart(True, "--silent") == "on", "sync_autostart 幂等")
        check(registry.sync_autostart(True, "--minimized") == "on", "启动参数变更时重新同步")
        check(registry.autostart_command() == registry.autostart_target("--minimized"), "启动命令已更新")
        registry.set_autostart(False)
        check(not registry.is_autostart_enabled(), "取消后状态为未启用")
        check(registry.sync_autostart(False, "--silent") == "off", "关闭态同步正常")

    print("\n[F] 环境备忘（卸载程序靠它判断数据目录是否被改走）")
    if not sys.platform.startswith("win"):
        print("  [SKIP] 非 Windows")
    else:
        note_root = os.path.join(_TMP, "note-data")
        registry.write_env_notes(note_root, paths.config_dir())
        check(os.path.normcase(registry.read_env_note("DataRoot")) == os.path.normcase(note_root),
              "数据目录已登记到 HKCU\\Software\\ClipSync")
        check(registry.read_env_note("ConfigDir") != "", "配置目录也已登记")
        check(registry.read_env_note("InstalledVersion") != "", "版本号已登记")
        registry.clear_env_notes()
        check(registry.read_env_note("DataRoot") == "", "登记项可清理（程序每次启动会重写）")

    print("\n[G] 空保管库读写（回归：profiles 曾被写成 list 导致登录保存崩溃）")
    from clipsync_win.config import CredentialStore

    store = CredentialStore(os.path.join(_TMP, "vault-test", "vault.json"))
    check(store.get("https://a|alice") is None, "空保管库查询返回 None（不抛异常）")
    store.put("https://a|alice", {"token": "t0", "user_id": "u1"})
    check(store.get("https://a|alice") == {"token": "t0", "user_id": "u1"}, "写入后可读出")
    store.put("https://a|alice", {"token": "t1", "user_id": "u1"})
    check(store.get("https://a|alice")["token"] == "t1", "覆盖写入正常")
    store.remove("https://a|alice")
    check(store.get("https://a|alice") is None, "删除后为空")

    print("\n[H] 安装登记读写（便携版自登记；安装版由 Inno 写 {GUID}_is1）")
    if not sys.platform.startswith("win"):
        print("  [SKIP] 非 Windows")
    else:
        ok = registry.write_uninstall_info(r"C:\Fake\unins000.exe")
        info = registry.read_install_info()
        check(bool(ok) and info.get("DisplayName") != "", "写入后能读到安装登记")
        check(info.get("DisplayVersion") == version_string(), f"版本号正确：{info.get('DisplayVersion')}")
        check('"' in (info.get("UninstallString") or ""), "卸载命令行带引号")
        check(info.get("InstallLocation") != "", "记录了安装位置")
        registry.clear_uninstall_info()
        check(registry.read_install_info() == {}, "清理后读不到登记项")

    print("\n" + "=" * 60)
    print(f"通过 {len(PASS)} 项，失败 {len(FAIL)} 项")
    for f in FAIL:
        print(f"  × {f}")
    return 1 if FAIL else 0


if __name__ == "__main__":
    import traceback

    code = 1
    try:
        code = main()
    except BaseException:
        traceback.print_exc()
        code = 1
    finally:
        shutil.rmtree(_TMP, ignore_errors=True)
    sys.exit(code)
