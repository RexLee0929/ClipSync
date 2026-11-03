"""HTTP 传输层：强制 TLS 1.2+、可选 CA 绑定与证书指纹锁定（pinning）。

安全默认：
  * 永远 https（除非显式 allow_insecure_http，仅用于本机回环调试）
  * 默认校验证书链；可指定私有 CA（推荐自建 CA，见服务端仓库的 tools/gen_ca.py）
  * 可锁定叶子证书 SHA-256 指纹：在 TLS 握手完成、发送任何业务数据之前校验，
    不匹配立即断开；直连与走代理两条路径都覆盖
  * 默认不信任系统代理（trust_env=False），避免私有服务器流量被劫持
"""

from __future__ import annotations

import hashlib
import socket
import ssl
from typing import Iterable, List, Optional, Set, Tuple

import requests
from requests.adapters import HTTPAdapter


class TLSError(Exception):
    pass


class TLSPinError(TLSError):
    pass


def normalize_pin(pin: str) -> str:
    return pin.strip().lower().replace(":", "").replace(" ", "")


def _patch_pool_manager(manager, pins: Set[str]):
    """把 manager 的 https 连接池换成带指纹校验的版本。"""
    base_cls = manager.pool_classes_by_scheme["https"]

    class _PinnedPool(base_cls):  # type: ignore[valid-type,misc]
        def _new_conn(self):  # noqa: N805
            conn = super()._new_conn()
            original_connect = conn.connect

            def _connect():
                original_connect()
                der = conn.sock.getpeercert(binary_form=True)
                if der is None:  # pragma: no cover
                    raise TLSPinError("服务端未提供证书")
                fp = hashlib.sha256(der).hexdigest()
                if fp not in pins:
                    raise TLSPinError(
                        "证书指纹不匹配（可能遭遇中间人攻击，或服务端已更换证书）\n"
                        f"实际: {fp}\n期望: {', '.join(sorted(pins))}"
                    )

            conn.connect = _connect
            return conn

    scheme_map = dict(manager.pool_classes_by_scheme)
    scheme_map["https"] = _PinnedPool
    manager.pool_classes_by_scheme = scheme_map


class PinningAdapter(HTTPAdapter):
    """在 TLS 握手完成后、发出任何 HTTP 数据之前校验证书指纹。"""

    def __init__(self, cafile: Optional[str] = None, pins: Iterable[str] = (), **kwargs):
        self.cafile = cafile
        self.pins: Set[str] = {normalize_pin(p) for p in pins if str(p).strip()}
        self._patched_managers: List[int] = []
        super().__init__(**kwargs)

    # ---------------------------------------------------------------- 连接池
    def _patch(self, manager):
        if not self.pins or id(manager) in self._patched_managers:
            return manager
        _patch_pool_manager(manager, self.pins)
        self._patched_managers.append(id(manager))
        return manager

    def init_poolmanager(self, connections, maxsize, block=False, **pool_kwargs):
        try:
            ctx = ssl.create_default_context(cafile=self.cafile) if self.cafile else ssl.create_default_context()
            ctx.minimum_version = ssl.TLSVersion.TLSv1_2
            pool_kwargs["ssl_context"] = ctx
        except Exception:  # pragma: no cover
            pass
        super().init_poolmanager(connections, maxsize, block=block, **pool_kwargs)
        self._patch(self.poolmanager)

    def proxy_manager_for(self, proxy: str, **proxy_kwargs):
        """代理场景同样需要锁定：隧道建立后拿到的仍是源站证书。"""
        manager = super().proxy_manager_for(proxy, **proxy_kwargs)
        return self._patch(manager)

    def cert_verify(self, conn, url, verify, cert):
        # 显式使用我们自己的 CA（私有 CA 场景），而不是 requests 默认的 certifi
        super().cert_verify(conn, url, self.cafile or verify, cert)


def build_session(cafile: Optional[str] = None, pins: Iterable[str] = (),
                  allow_insecure_http: bool = False,
                  use_system_proxy: bool = False) -> requests.Session:
    s = requests.Session()
    s.trust_env = bool(use_system_proxy)
    s.mount("https://", PinningAdapter(cafile=cafile, pins=pins))
    s.mount("http://", HTTPAdapter())
    s.headers.update({"User-Agent": "ClipSync-Client/1.0"})
    return s


def check_url(url: str, allow_insecure_http: bool = False) -> str:
    url = url.rstrip("/")
    if url.startswith("http://"):
        if not allow_insecure_http:
            raise TLSError(
                "拒绝使用明文 HTTP。请改用 https://（自建 CA 见服务端仓库的 tools/gen_ca.py）；"
                "若确为 127.0.0.1 本机调试，可在设置里勾选「允许不安全 HTTP」。"
            )
    elif not url.startswith("https://"):
        raise TLSError(f"不支持的协议: {url}")
    return url


def fetch_cert_fingerprints(host: str, port: int = 443, cafile: Optional[str] = None,
                            timeout: float = 8.0) -> List[str]:
    """连接服务端并取回证书链上每一张证书的 SHA-256 指纹（叶子在前）。"""
    ctx = ssl.create_default_context(cafile=cafile) if cafile else ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    with socket.create_connection((host, port), timeout=timeout) as sock:
        with ctx.wrap_socket(sock, server_hostname=host) as tls:
            out: List[str] = []
            getter = getattr(tls, "getpeercertchain", None)
            if getter:
                try:
                    for der in getter() or []:
                        out.append(hashlib.sha256(der).hexdigest())
                except Exception:
                    out = []
            if not out:
                der = tls.getpeercert(binary_form=True)
                if der:
                    out.append(hashlib.sha256(der).hexdigest())
            return out
