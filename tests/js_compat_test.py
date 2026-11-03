"""跨端互操作测试：Python 加密 → Node(WebCrypto) 解密，反之亦然。

这是 iOS 快捷指令能否与 Windows 客户端互通的关键验证。
需要本机有 node。

    python tests/js_compat_test.py
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tests"))
from _paths import server_file  # noqa: E402
sys.path.insert(0, os.path.join(ROOT, "client"))

from clipsync_core import crypto, framing  # noqa: E402

PASS, FAIL = [], []


def check(cond, msg):
    (PASS if cond else FAIL).append(msg)
    print(("  [OK]   " if cond else "  [FAIL] ") + msg)


NODE_SCRIPT = r"""
global.window = global;
if (!global.crypto) { global.crypto = require('crypto').webcrypto; }
require(process.argv[2]);          // crypto.js -> window.CSCrypto
const C = global.CSCrypto;
const fs = require('fs');
const data = JSON.parse(fs.readFileSync(process.argv[3], 'utf8'));

(async () => {
  const out = {};
  const keys = await C.deriveKeys(data.password, C.b64uToBytes(data.salt), data.iterations);
  out.authKey = C.bytesToB64u(keys.authKey);
  out.master  = C.bytesToB64u(keys.master);

  const dek = await C.unwrapDek(keys.master, C.b64uToBytes(data.wrapped));
  out.dek = C.bytesToB64u(dek);

  const plain = await C.openSealed(dek, C.b64uToBytes(data.blob),
                                   C.itemAad(data.userId, data.itemId));
  const p = C.unpackPayload(plain);
  out.kind = p.kind; out.name = p.name; out.mime = p.mime;
  out.bodyHex = Array.from(p.body).map(b => b.toString(16).padStart(2, '0')).join('');
  out.bodyText = C.fromUtf8(p.body);

  const pprev = await C.openSealed(dek, C.b64uToBytes(data.preview),
                                   C.previewAad(data.userId, data.itemId));
  out.preview = JSON.parse(C.fromUtf8(pprev));

  // 反向：JS 加密一条，交给 Python 解
  const itemId2 = data.itemId2;
  const body2 = C.utf8(data.text2);
  const plain2 = C.packPayload(C.KIND.text, '', 'text/plain; charset=utf-8', body2);
  const blob2 = await C.seal(dek, plain2, C.itemAad(data.userId, itemId2));
  out.blob2 = C.bytesToB64u(blob2);
  const prev2 = await C.seal(dek, C.buildPreviewPlain(C.KIND.text, '', 'text/plain; charset=utf-8', body2),
                             C.previewAad(data.userId, itemId2));
  out.preview2 = C.bytesToB64u(prev2);

  console.log(JSON.stringify(out));
})().catch(e => { console.error(String(e && e.stack || e)); process.exit(1); });
"""


def main():
    node = shutil.which("node")
    if not node:
        print("未找到 node，跳过跨端互操作测试")
        return 0

    with tempfile.TemporaryDirectory() as tmp:
        password = "correct horse battery staple 中文密码"
        salt = crypto.rand(16)
        iterations = 150_000
        auth_key, master = crypto.derive_keys(password, salt, iterations)
        dek = crypto.generate_dek()
        wrapped = crypto.wrap_dek(master, dek)

        user_id, item_id = "u" * 32, "i" * 32
        text = "机密内容 TOP-SECRET 9527\n第二行 🌏"
        plain = framing.pack_payload(framing.KIND_TEXT, "", "text/plain; charset=utf-8",
                                     text.encode("utf-8"))
        blob = crypto.seal(dek, plain, crypto.item_aad(user_id, item_id))
        prev_plain = framing.build_preview(framing.KIND_TEXT, "", "text/plain; charset=utf-8",
                                           text.encode("utf-8")).to_plaintext()
        preview = crypto.seal(dek, prev_plain, crypto.preview_aad(user_id, item_id))

        item_id2 = "j" * 32
        text2 = "JS 加密的内容 ← 由 Python 解开"

        payload = {
            "password": password,
            "salt": crypto.b64u(salt),
            "iterations": iterations,
            "wrapped": crypto.b64u(wrapped),
            "userId": user_id,
            "itemId": item_id,
            "blob": crypto.b64u(blob),
            "preview": crypto.b64u(preview),
            "itemId2": item_id2,
            "text2": text2,
        }
        data_path = os.path.join(tmp, "data.json")
        with open(data_path, "w", encoding="utf-8") as f:
            json.dump(payload, f)

        script_path = os.path.join(tmp, "run.js")
        with open(script_path, "w", encoding="utf-8") as f:
            f.write(NODE_SCRIPT)

        print("\n[1] Node(WebCrypto) 解 Python 的密文")
        r = subprocess.run([node, script_path, server_file("clipsync", "static", "ios", "crypto.js"),
                            data_path], capture_output=True, text=True, timeout=120)
        if r.returncode != 0:
            check(False, f"Node 端失败：{r.stderr[:300]}")
            return 1
        out = json.loads(r.stdout)

        check(out["authKey"] == crypto.b64u(auth_key), "PBKDF2+HKDF 派生结果一致（auth_key）")
        check(out["master"] == crypto.b64u(master), "PBKDF2+HKDF 派生结果一致（master）")
        check(out["dek"] == crypto.b64u(dek), "DEK 解包裹结果一致")
        check(out["bodyText"] == text, "AES-GCM 正文解密一致（含中文与 emoji）")
        check(out["kind"] == framing.KIND_TEXT and out["mime"] == "text/plain; charset=utf-8",
              "帧格式解析一致（kind / mime）")
        check(out["preview"]["s"].startswith("机密内容"), "加密预览解密一致")

        print("\n[2] Python 解 Node(WebCrypto) 的密文")
        blob2 = crypto.unb64u(out["blob2"])
        plain2 = crypto.open_sealed(dek, blob2, crypto.item_aad(user_id, item_id2))
        p2 = framing.unpack_payload(plain2)
        check(p2.text() == text2, f"反向解密一致：{p2.text()}")

        prev2 = crypto.open_sealed(dek, crypto.unb64u(out["preview2"]),
                                   crypto.preview_aad(user_id, item_id2))
        check(framing.Preview.from_plaintext(prev2).snippet.startswith("JS 加密的内容"),
              "反向预览解密一致")

        print("\n[3] 篡改检测（AAD 绑定）")
        try:
            crypto.open_sealed(dek, blob, crypto.item_aad("other-user-id-xxxx", item_id))
            check(False, "换用户后仍解密成功 = 危险")
        except Exception:
            check(True, "换用户 ID 后 GCM 认证失败（AAD 绑定生效）")

    print("\n" + "=" * 62)
    print(f"通过 {len(PASS)} 项，失败 {len(FAIL)} 项")
    for f in FAIL:
        print(f"  × {f}")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
