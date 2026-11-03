"""端到端冒烟测试：起服务端进程内实例 → 注册 → 登录 → 上传/列表/预览/下载/延长/删除。

运行（在 ClipSync 目录下）：
    .venv/Scripts/python.exe tests/e2e_test.py
"""

from __future__ import annotations

import os
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "client"))
sys.path.insert(0, os.path.join(ROOT, "tests"))
from _paths import require_server  # noqa: E402
sys.path.insert(0, require_server())   # 服务端已独立成 ../ClipSync Server

from fastapi.testclient import TestClient  # noqa: E402

from clipsync.api import App  # noqa: E402
from clipsync.config import Config  # noqa: E402
from clipsync.db import init_db  # noqa: E402

from clipsync_core import crypto, framing  # noqa: E402
from clipsync_core.client import ApiError, ClipSyncClient  # noqa: E402

PASS, FAIL = [], []


def check(cond, msg):
    if cond:
        PASS.append(msg)
        print(f"  [OK]   {msg}")
    else:
        FAIL.append(msg)
        print(f"  [FAIL] {msg}")


def make_server(tmp):
    cfg = Config({
        "data_dir": tmp,
        "limits": {
            "max_item_bytes": 2 * 1024 * 1024,
            "max_preview_bytes": 64 * 1024,
            "max_total_bytes_per_user": 8 * 1024 * 1024,
            "max_items_per_user": 50,
            "default_ttl_seconds": 3600,
            "min_ttl_seconds": 60,
            "max_ttl_seconds": 7 * 86400,
            "list_page_size": 20,
            "list_max_page_size": 200,
        },
        "server_secret": "test-secret",
        "kdf_default_iterations": 120_000,   # 测试用，降低迭代次数
        "kdf_min_iterations": 100_000,
        "ios_relay_enabled": True,
    }, "")
    cfg._derive_paths()
    os.makedirs(cfg["storage_dir"], exist_ok=True)
    init_db(cfg["db_path"])
    app = App(cfg)
    app.app.state.cfg = cfg
    return app, cfg


def main():
    with tempfile.TemporaryDirectory() as tmp:
        app, cfg = make_server(tmp)
        base = "https://clipsync.test"
        client = TestClient(app.app, base_url=base)

        print("\n[1] 服务端信息与注册")
        c = ClipSyncClient(base, allow_insecure_http=True)
        # 把 TestClient 挂进去（绕过真实网络）
        c.session = client
        c.base_url = base

        info = c.server_info()
        check(info.limits.get("max_item_bytes") == 2 * 1024 * 1024, "服务端返回限制信息")
        check(info.limits["default_ttl_seconds"] == 3600, f"默认有效期 {info.limits['default_ttl_seconds']}")
        # 客户端登录后会把这个版本号记进 Profile，设置里的服务器列表要显示它
        check(bool(info.version), f"服务端自报版本号（{info.version}）")

        # 连接卡片上的「延迟」走 ping：打最轻的 /health，返回毫秒数
        ms = c.ping()
        check(isinstance(ms, float) and ms >= 0, f"延迟探测可用（{ms:.2f} ms）")

        c.register("alice", "Correct-Horse-Battery-42")
        check(c.state is not None and c.state.dek is not None, "注册成功并解出 DEK")
        uid = c.state.user_id

        print("\n[2] 重复注册 / 错误密码")
        try:
            c2 = ClipSyncClient(base, allow_insecure_http=True); c2.session = client; c2.base_url = base
            c2.register("alice", "another-password")
            check(False, "重复注册应被拒绝")
        except ApiError as e:
            check(e.code == "exists", f"重复注册被拒绝（{e.code}）")
        try:
            c3 = ClipSyncClient(base, allow_insecure_http=True); c3.session = client; c3.base_url = base
            c3.login("alice", "wrong-password")
            check(False, "错误密码应被拒绝")
        except ApiError as e:
            check(e.code == "bad_credentials", f"错误密码被拒绝（{e.code}）")

        print("\n[3] 上传与下载（文本）")
        secret = "这是一段绝密内容 TOP-SECRET-9527\n第二行"
        item = c.upload_text(secret, ttl=7200)
        got = c.download(item.id)
        check(got.text() == secret, "文本往返一致")
        check(got.kind == framing.KIND_TEXT, "类型正确")

        print("\n[4] 上传图片与文件（含预览）")
        png = bytes(range(256)) * 40 + b"\x89PNG\r\n\x1a\nFAKE"
        img = c.upload_image(png, name="shot.png", mime="image/png", thumb=b"\xff\xd8\xff\xe0thumb")
        pdf = c.upload_file(b"%PDF-1.7 fake", name="报告.pdf", mime="application/pdf")
        check(c.download(img.id).body == png, "图片往返一致")
        check(c.download(pdf.id).name == "报告.pdf", "文件名往返一致")

        print("\n[5] 历史列表 + 加密预览（不拉正文）")
        items = c.list_items(limit=20)
        check(len(items) == 3, f"列表返回 {len(items)} 条")
        prevs = c.previews(items)
        p0 = prevs[img.id]
        check(p0 is not None and p0.kind == framing.KIND_IMAGE, "图片预览可解密")
        check(p0.name == "shot.png", "预览含文件名")
        tid = [i for i in items if i.id == pdf.id][0]
        check(prevs[tid.id].snippet == "报告.pdf", "文件预览片段正确")

        print("\n[6] 服务端磁盘上只有密文")
        leak = False
        for root, _d, files in os.walk(cfg["storage_dir"]):
            for f in files:
                data = open(os.path.join(root, f), "rb").read()
                if b"TOP-SECRET-9527" in data or "报告.pdf".encode("utf-8") in data:
                    leak = True
        check(not leak, "磁盘密文中不含任何明文关键词")
        conn = __import__("clipsync.db", fromlist=["db"]).connect(cfg["db_path"])
        row = conn.execute("SELECT preview FROM items WHERE id=?", (pdf.id,)).fetchone()
        check("报告".encode("utf-8") not in bytes(row["preview"]), "数据库里的预览字段也是密文")
        conn.close()

        print("\n[7] 有效期：延长与上限钳制")
        before = c.item_meta(item.id).expires_at
        after = c.extend(item.id, 3600)
        check(after.expires_at > before, f"延长有效期生效 ({before} -> {after.expires_at})")
        clamped = c.extend(item.id, 999 * 86400)
        max_ttl = cfg.limits["max_ttl_seconds"]
        check(clamped.expires_at <= int(time.time()) + max_ttl + 5, "延长被上限钳制")

        print("\n[8] 配额与大小限制")
        try:
            c.upload_file(b"x" * (3 * 1024 * 1024), name="big.bin")
            check(False, "超大上传应被拒绝")
        except ApiError as e:
            check(e.status == 413, f"超过单条上限被拒绝（HTTP {e.status}）")

        print("\n[9] 越权与鉴权")
        bob = ClipSyncClient(base, allow_insecure_http=True); bob.session = client; bob.base_url = base
        bob.register("bob", "bob-password-xyz")
        try:
            bob.download(item.id)
            check(False, "跨用户下载应被拒绝")
        except ApiError as e:
            check(e.status == 404, f"跨用户下载被拒绝（HTTP {e.status}）")
        try:
            bob.extend(item.id, 60)
            check(False, "跨用户改有效期应被拒绝")
        except ApiError as e:
            check(e.status == 404, f"跨用户改有效期被拒绝（HTTP {e.status}）")

        noauth = ClipSyncClient(base, allow_insecure_http=True); noauth.session = client; noauth.base_url = base
        try:
            noauth.list_items()
            check(False, "无令牌访问应被拒绝")
        except ApiError as e:
            check(e.status == 401, f"无令牌访问被拒绝（HTTP {e.status}）")

        print("\n[10] 令牌与设备绑定")
        stolen = ClipSyncClient(base, allow_insecure_http=True, device_id="deadbeefdeadbeef")
        stolen.session = client; stolen.base_url = base
        stolen.state = c.state
        try:
            stolen.list_items()
            check(False, "换设备 ID 使用令牌应被拒绝")
        except ApiError as e:
            check(e.code == "device_mismatch", f"令牌被搬到别的设备即失效（{e.code}）")

        print("\n[11] iOS 客户端限制")
        ios = ClipSyncClient(base, allow_insecure_http=True, client_type="ios")
        ios.session = client; ios.base_url = base
        ios.login("alice", "Correct-Horse-Battery-42")
        check(len(ios.list_items()) == 3, "iOS 可读取列表")
        check(ios.download(item.id).text() == secret, "iOS 可下载并解密")
        try:
            ios.delete(item.id)
            check(False, "iOS 删除应被拒绝")
        except ApiError as e:
            check(e.status == 403, f"iOS 删除被服务端拒绝（HTTP {e.status}）")
        try:
            ios.extend(item.id, 60)
            check(False, "iOS 延长有效期应被拒绝")
        except ApiError as e:
            check(e.status == 403, f"iOS 延长被服务端拒绝（HTTP {e.status}）")

        print("\n[12] 删除与清理")
        c.delete(pdf.id)
        check(c.list_items(limit=20)[0].id != pdf.id, "删除生效")
        n = c.clear_all()
        check(len(c.list_items(limit=20)) == 0, "清空历史生效")

        print("\n[13] 过期自动清理")
        exp_item = c.upload_text("很快过期", ttl=60)
        # 直接把过期时间拨到过去，验证清理任务
        _c = __import__("clipsync.db", fromlist=["db"]).connect(cfg["db_path"])
        _c.execute("UPDATE items SET expires_at=? WHERE id=?", (int(time.time()) - 1, exp_item.id))
        _c.commit()
        _c.close()
        removed = app.cleanup_once()
        check(removed >= 1, f"清理任务删除了 {removed} 条过期条目")
        try:
            c.download(exp_item.id)
            check(False, "过期条目应不可下载")
        except ApiError as e:
            check(e.status == 404, f"过期条目不可下载（HTTP {e.status}）")

        print("\n[14] 设备撤销")
        devs = c.devices()
        check(any(d["current"] for d in devs), "设备列表含当前设备")
        try:
            c.revoke_device([d for d in devs if d["current"]][0]["id"])
            check(False, "不能撤销当前设备")
        except ApiError as e:
            check(e.status == 400, f"拒绝撤销当前设备（HTTP {e.status}）")
        other = [d for d in devs if not d["current"]]
        if other:
            c.revoke_device(other[0]["id"])
            check(True, f"撤销其它设备 {other[0]['id'][:8]}…")

        print("\n[15] 用户设置与会话终止")
        c.update_settings(default_ttl=1800)
        check(c.me()["default_ttl"] == 1800, "用户级默认有效期已更新")
        c.logout()
        try:
            c.list_items()
            check(False, "登出后应失效")
        except ApiError as e:
            check(e.status == 401, f"登出后令牌失效（HTTP {e.status}）")

    print("\n" + "=" * 60)
    print(f"通过 {len(PASS)} 项，失败 {len(FAIL)} 项")
    if FAIL:
        for f in FAIL:
            print(f"  × {f}")
        return 1
    print("全部通过 ✅")
    return 0


if __name__ == "__main__":
    sys.exit(main())
