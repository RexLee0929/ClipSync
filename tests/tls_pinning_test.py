"""TLS 证书锁定实测：起一个自签证书的 HTTPS 服务端，验证

  1) 指定私有 CA  -> 连接成功
  2) 锁定正确指纹 -> 连接成功
  3) 锁定错误指纹 -> 握手阶段即失败（不会发出任何请求）
  4) 不指定 CA 也不锁定 -> 自签证书被拒绝
"""

from __future__ import annotations

import datetime
import hashlib
import os
import socket
import sys
import tempfile
import threading

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "client"))
sys.path.insert(0, os.path.join(ROOT, "tests"))
from _paths import require_server  # noqa: E402
sys.path.insert(0, require_server())   # 服务端已独立成 ../ClipSync Server

import uvicorn  # noqa: E402
from cryptography import x509  # noqa: E402
from cryptography.hazmat.primitives import hashes, serialization  # noqa: E402
from cryptography.hazmat.primitives.asymmetric import ec  # noqa: E402
from cryptography.x509.oid import NameOID  # noqa: E402

from clipsync.api import App  # noqa: E402
from clipsync.config import Config  # noqa: E402
from clipsync.db import init_db  # noqa: E402

from clipsync_core.client import ApiError, ClipSyncClient  # noqa: E402
from clipsync_core.net import fetch_cert_fingerprints  # noqa: E402

PASS, FAIL = [], []


def check(cond, msg):
    (PASS if cond else FAIL).append(msg)
    print(("  [OK]   " if cond else "  [FAIL] ") + msg)


def make_self_signed(cert_path: str, key_path: str):
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=30))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName("localhost"),
                                                    x509.IPAddress(__import__("ipaddress").ip_address("127.0.0.1"))]),
                       critical=False)
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    with open(cert_path, "wb") as f:
        f.write(cert.public_bytes(serialization.Encoding.PEM))
    with open(key_path, "wb") as f:
        f.write(key.private_bytes(serialization.Encoding.PEM,
                                  serialization.PrivateFormat.TraditionalOpenSSL,
                                  serialization.NoEncryption()))
    return hashlib.sha256(cert.public_bytes(serialization.Encoding.DER)).hexdigest()


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def main():
    with tempfile.TemporaryDirectory() as tmp:
        cert_path = os.path.join(tmp, "server.pem")
        key_path = os.path.join(tmp, "server.key")
        good_pin = make_self_signed(cert_path, key_path)

        cfg = Config({"data_dir": os.path.join(tmp, "data"), "server_secret": "s"}, "")
        cfg._derive_paths()
        os.makedirs(cfg["storage_dir"], exist_ok=True)
        init_db(cfg["db_path"])
        app = App(cfg).app

        port = free_port()
        uvicorn_cfg = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error",
                                     ssl_certfile=cert_path, ssl_keyfile=key_path)
        server = uvicorn.Server(uvicorn_cfg)
        th = threading.Thread(target=server.run, daemon=True)
        th.start()
        for _ in range(80):
            try:
                socket.create_connection(("127.0.0.1", port), timeout=0.5).close()
                break
            except OSError:
                import time
                time.sleep(0.1)

        base = f"https://localhost:{port}"
        print(f"\n[1] 自签证书 HTTPS 服务端已启动 {base}")
        print(f"    证书指纹 sha256:{good_pin[:32]}…")

        fps = fetch_cert_fingerprints("localhost", port)
        check(good_pin in fps, "探测到的指纹与实际证书一致")

        print("\n[2] 使用私有 CA 连接")
        try:
            c = ClipSyncClient(base, cafile=cert_path)
            info = c.server_info()
            check(info.name == "ClipSync Server" and bool(info.version),
                  f"私有 CA 连接成功并取到服务端信息（{info.name} v{info.version}）")
        except Exception as e:
            check(False, f"私有 CA 连接失败：{e}")

        print("\n[3] 锁定正确指纹")
        try:
            c = ClipSyncClient(base, cafile=cert_path, pins=[good_pin])
            check(c.server_info().name == "ClipSync Server", "指纹匹配时连接成功")
        except Exception as e:
            check(False, f"指纹匹配却失败：{e}")

        print("\n[4] 锁定错误指纹（模拟中间人）")
        bad = "0" * 64
        try:
            c = ClipSyncClient(base, cafile=cert_path, pins=[bad])
            c.server_info()
            check(False, "错误指纹应被拒绝")
        except ApiError as e:
            check("TLS" in str(e) or "tls" in str(e), f"错误指纹被拒绝：{str(e)[:60]}…")
        except Exception as e:
            check("pin" in str(e).lower() or "指纹" in str(e), f"错误指纹被拒绝：{type(e).__name__}: {str(e)[:60]}")

        print("\n[5] 既不指定 CA 也不锁定指纹")
        try:
            c = ClipSyncClient(base)
            c.server_info()
            check(False, "自签证书应在无 CA 时被拒绝")
        except ApiError as e:
            check("TLS" in str(e), f"自签证书被拒绝：{str(e)[:60]}…")
        except Exception as e:
            check(False, f"应以 TLS 错误失败，实际：{type(e).__name__}: {e}")

        print("\n[6] 拒绝明文 HTTP")
        try:
            ClipSyncClient(f"http://localhost:{port}")
            check(False, "明文 HTTP 应被拒绝")
        except Exception as e:
            check("明文" in str(e) or "HTTP" in str(e), f"明文 HTTP 被拒绝：{str(e)[:50]}…")

        server.should_exit = True

    print("\n" + "=" * 60)
    print(f"通过 {len(PASS)} 项，失败 {len(FAIL)} 项")
    for f in FAIL:
        print(f"  × {f}")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
