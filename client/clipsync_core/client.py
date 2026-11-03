"""ClipSync API 客户端（与服务端 /api/v1 对应）。

所有加解密都在本地完成：上传的是密文，下载后本地解密。
服务端返回的每条记录里只有 id / 大小 / 时间 / 加密预览，正文需显式按需拉取。
"""

from __future__ import annotations

import json
import platform
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

import requests

from . import API_PREFIX, CLIENT_PC, PROTOCOL_VERSION
from . import crypto
from . import framing
from .framing import KIND_FILE, KIND_IMAGE, KIND_TEXT, Payload, Preview
from .net import build_session, check_url


class ApiError(Exception):
    def __init__(self, message: str, status: int = 0, code: str = "error", payload: Any = None):
        super().__init__(message)
        self.status = status
        self.code = code
        self.payload = payload or {}


def _bad_body_message(resp) -> str:
    """服务器回了 2xx，但内容不是 JSON —— 把「为什么」说成人话。

    用户截图里的 `JSONDecodeError: Expecting value: line 1 column 1 (char 0)`
    就是这么冒出来的：地址指到了网站首页（HTML）、或者请求被反向代理 / 网关
    接走了，requests 一 `json()` 就炸，栈里的异常名对用户没有任何意义。
    """
    ctype = (resp.headers.get("Content-Type") or "").split(";")[0].strip().lower()
    server = (resp.headers.get("Server") or "").lower()
    body = (resp.text or "").strip()
    snippet = " ".join(body.split())[:80]
    if "备案" in body or "edgeone" in server:
        # 腾讯云 EdgeOne / 阿里云 CDN 对未备案域名的标准动作：任何路径都回
        # 一个 200 的「备案」提示页。用户看到的是「刷新失败」，根因在域名
        why = ("域名被 CDN 拦在了备案页上（多半是域名没完成 ICP 备案，"
               "或备案信息刚被撤下）")
    elif ctype in ("text/html", "application/xhtml+xml") or body[:1] == "<":
        why = "这个地址返回的是网页，不是 ClipSync 接口（地址可能填成了网站首页，或服务端没起来）"
    elif not body:
        why = "服务器返回了空响应（服务端可能没正常启动，或网关把响应吞了）"
    else:
        why = "服务器返回的不是 JSON（地址可能指到了别的服务）"
    tail = f"HTTP {resp.status_code}"
    if ctype:
        tail += f" · {ctype}"
    tail += f" · 开头：{snippet or '（空）'}"
    return f"{why}。\n\n{tail}\n{resp.url}"


@dataclass
class ServerInfo:
    name: str = ""
    version: str = ""
    protocol: int = 0
    limits: Dict[str, int] = field(default_factory=dict)
    ios_bridge_enabled: bool = False
    ios_relay_enabled: bool = False
    allow_registration: bool = True
    #: 服务端要求邀请码时，注册必须带上 registration_token
    require_registration_token: bool = False

    def get(self, key: str, default: Any = None):
        return self.limits.get(key, default)


@dataclass
class ItemMeta:
    id: str
    size: int
    created_at: int
    expires_at: int

    @property
    def expired(self) -> bool:
        return self.expires_at <= time.time()

    def remain_seconds(self) -> int:
        return max(0, int(self.expires_at - time.time()))


@dataclass
class SessionState:
    base_url: str
    username: str
    user_id: str
    token: str
    expires_at: int
    dek: bytes
    kdf_salt: bytes
    kdf_iterations: int
    wrapped_dek: bytes
    default_ttl: int
    device_id: str


class ClipSyncClient:
    """一个「服务器 + 账号」的连接。"""

    def __init__(
        self,
        base_url: str,
        *,
        cafile: Optional[str] = None,
        pins: Optional[List[str]] = None,
        allow_insecure_http: bool = False,
        client_type: str = CLIENT_PC,
        device_id: Optional[str] = None,
        device_name: Optional[str] = None,
        timeout: float = 30.0,
        use_system_proxy: bool = False,
    ):
        self.base_url = check_url(base_url, allow_insecure_http)
        self.cafile = cafile
        self.pins = pins or []
        self.allow_insecure_http = allow_insecure_http
        self.client_type = client_type
        self.device_id = device_id or crypto.new_uuid()
        self.device_name = device_name or f"{platform.node()}/{platform.system()}"
        self.timeout = timeout
        # 默认不信任系统代理：私有服务器流量不应被任何中间人（含企业代理）解密
        self.session = build_session(cafile=cafile, pins=self.pins,
                                     allow_insecure_http=allow_insecure_http,
                                     use_system_proxy=use_system_proxy)
        self.state: Optional[SessionState] = None

    # ---------------------------------------------------------------- 底层
    def _url(self, path: str) -> str:
        return self.base_url + API_PREFIX + path

    def _headers(self) -> Dict[str, str]:
        h = {
            "X-CS-Version": str(PROTOCOL_VERSION),
            "X-CS-Client": self.client_type,
            "X-CS-Device-Id": self.device_id,
        }
        try:
            h["X-CS-Device-Name"] = self.device_name.encode("utf-8").decode("ascii", "ignore") or "device"
        except Exception:
            h["X-CS-Device-Name"] = "device"
        if self.state:
            h["Authorization"] = f"Bearer {self.state.token}"
        return h

    def _request(self, method: str, path: str, *, json_body: Any = None,
                 files: Any = None, params: Any = None, raw: bool = False):
        try:
            resp = self.session.request(
                method,
                self._url(path),
                headers=self._headers(),
                json=json_body,
                files=files,
                params=params,
                timeout=self.timeout,
            )
        except requests.exceptions.SSLError as e:
            raise ApiError(f"TLS 校验失败：{e}", code="tls_error") from e
        except requests.exceptions.RequestException as e:
            raise ApiError(f"网络错误：{e}", code="network_error") from e

        if resp.status_code >= 400:
            detail, code = resp.text, "error"
            try:
                payload = resp.json()
                detail = payload.get("detail", resp.text)
                code = payload.get("code", "error")
            except Exception:
                pass
            raise ApiError(detail, status=resp.status_code, code=code)
        if raw:
            return resp
        if not resp.content:
            return {}
        try:
            return resp.json()
        except ValueError:
            # 这里以前直接 `return resp.json()`：地址填错时用户只看到
            # 「JSONDecodeError: Expecting value: line 1 column 1 (char 0)」，
            # 既不知道是哪一步、也不知道连的是哪个地址
            raise ApiError(_bad_body_message(resp), status=resp.status_code,
                           code="bad_response") from None

    # ---------------------------------------------------------------- 延迟
    def ping(self, samples: int = 3) -> float:
        """探测一次往返延迟（毫秒）：打最轻的接口，取最快的一次。

        为什么取最小值：单次 RTT 会被系统调度、Wi-Fi 重传带偏，最小值最接近
        链路真实往返时间。第一次采样顺带包含 TLS 握手，取 min 正好把它剔掉
        （连接建立后同一 Session 复用连接，后续采样才是纯往返）。

        优先 `/health`（服务端不校验身份、不落库）；老服务端没有这个接口时
        退到 `/server/info`。
        """
        path = "/health"
        best: Optional[float] = None
        for _ in range(max(1, int(samples))):
            t0 = time.perf_counter()
            try:
                self._request("GET", path)
            except ApiError as e:
                if path == "/health" and e.status == 404:
                    path = "/server/info"
                    continue
                raise
            dt = (time.perf_counter() - t0) * 1000.0
            best = dt if best is None else min(best, dt)
        return best if best is not None else 0.0

    # ---------------------------------------------------------------- 服务端信息
    def server_info(self) -> ServerInfo:
        d = self._request("GET", "/server/info")
        return ServerInfo(
            name=d.get("name", ""),
            version=d.get("version", ""),
            protocol=int(d.get("protocol") or 0),
            limits=d.get("limits", {}) or {},
            ios_bridge_enabled=bool(d.get("ios_bridge_enabled")),
            ios_relay_enabled=bool(d.get("ios_relay_enabled")),
            allow_registration=bool(d.get("allow_registration", True)),
            require_registration_token=bool(d.get("require_registration_token")),
        )

    def fetch_kdf_params(self, username: str) -> Dict[str, Any]:
        """取回该账号的 KDF 参数。账号不存在时服务端返回由 HMAC 派生的确定性伪参数，
        以避免用户名枚举。"""
        return self._request("POST", "/auth/params", json_body={"username": username})

    # ---------------------------------------------------------------- 注册 / 登录
    def register(self, username: str, password: str, iterations: Optional[int] = None,
                 token: Optional[str] = None) -> SessionState:
        """注册。服务端开了邀请码（registration_token）时，token 必填。

        零知识架构下「建号」只能在有密码的这一侧做：本地派生 auth_key、
        用 master key 包住 DEK，再把结果发给服务端 —— 服务端拿不到密码，
        也就没法替你建号（所以没有「管理员后台加用户」这种功能）。
        """
        if iterations is None:
            try:
                iterations = int(self.server_info().get("kdf_default_iterations") or crypto.DEFAULT_ITERATIONS)
            except Exception:
                iterations = crypto.DEFAULT_ITERATIONS
        it = max(crypto.MIN_ITERATIONS, int(iterations))
        salt = crypto.rand(16)
        auth_key, master = crypto.derive_keys(password, salt, it)
        dek = crypto.generate_dek()
        wrapped = crypto.wrap_dek(master, dek)
        body = {
            "username": username,
            "auth_key": crypto.b64u(auth_key),
            "kdf": {"algo": crypto.KDF_ALGO, "salt": crypto.b64u(salt), "iterations": it},
            "wrapped_dek": crypto.b64u(wrapped),
        }
        if token:
            body["registration_token"] = token
        d = self._request("POST", "/auth/register", json_body=body)
        return self._absorb_login(d, username, password, dek)

    def login(self, username: str, password: str) -> SessionState:
        params = self.fetch_kdf_params(username)
        it = int(params.get("iterations") or crypto.DEFAULT_ITERATIONS)
        salt = crypto.unb64u(params["salt"])
        auth_key, master = crypto.derive_keys(password, salt, it)
        d = self._request("POST", "/auth/login", json_body={"username": username, "auth_key": crypto.b64u(auth_key)})
        try:
            wrapped = crypto.unb64u(d["wrapped_dek"])
            dek = crypto.unwrap_dek(master, wrapped)
            return self._absorb_login(d, username, password, dek)
        except Exception:
            token = d.get("token") if isinstance(d, dict) else None
            if isinstance(token, str) and token and (self.state is None or token != self.state.token):
                try:
                    headers = self._headers()
                    headers["Authorization"] = f"Bearer {token}"
                    self.session.request("POST", self._url("/auth/logout"), headers=headers,
                                         json={}, timeout=min(self.timeout, 5.0), allow_redirects=False)
                except Exception:
                    pass
            raise

    def _absorb_login(self, d: Dict[str, Any], username: str, password: str, dek: bytes) -> SessionState:
        self.state = SessionState(
            base_url=self.base_url,
            username=username,
            user_id=d["user_id"],
            token=d["token"],
            expires_at=int(d.get("expires_at", 0)),
            dek=dek,
            kdf_salt=crypto.unb64u(d["kdf"]["salt"]),
            kdf_iterations=int(d["kdf"]["iterations"]),
            wrapped_dek=crypto.unb64u(d["wrapped_dek"]),
            default_ttl=int(d.get("settings", {}).get("default_ttl", 86400)),
            device_id=self.device_id,
        )
        return self.state

    def resume(self, state: SessionState) -> SessionState:
        """用保管库里保存的会话恢复登录（不要求重新输入密码）。"""
        self.state = state
        self.device_id = state.device_id
        try:
            self.me()
        except ApiError:
            self.state = None
            raise
        return state

    def rekey(self, old_password: str, new_password: str, iterations: Optional[int] = None) -> Dict[str, Any]:
        """修改密码：DEK 不变，只用新密钥重新包裹一次。服务端拿不到 DEK。"""
        st = self._require()
        old_auth, _ = crypto.derive_keys(old_password, st.kdf_salt, st.kdf_iterations)
        it = int(iterations or st.kdf_iterations)
        new_salt = crypto.rand(16)
        new_auth, new_master = crypto.derive_keys(new_password, new_salt, it)
        new_wrapped = crypto.wrap_dek(new_master, st.dek)
        d = self._request(
            "POST",
            "/auth/rekey",
            json_body={
                "old_auth_key": crypto.b64u(old_auth),
                "auth_key": crypto.b64u(new_auth),
                "kdf": {"algo": crypto.KDF_ALGO, "salt": crypto.b64u(new_salt), "iterations": it},
                "wrapped_dek": crypto.b64u(new_wrapped),
            },
        )
        st.kdf_salt = new_salt
        st.kdf_iterations = it
        st.wrapped_dek = new_wrapped
        return d

    def logout(self):
        try:
            self._request("POST", "/auth/logout", json_body={})
        finally:
            self.state = None

    # ---------------------------------------------------------------- 账号
    def me(self) -> Dict[str, Any]:
        return self._request("GET", "/me")

    def update_settings(self, default_ttl: Optional[int] = None) -> Dict[str, Any]:
        body = {}
        if default_ttl is not None:
            body["default_ttl"] = int(default_ttl)
        return self._request("PATCH", "/me/settings", json_body=body)

    def devices(self) -> List[Dict[str, Any]]:
        return self._request("GET", "/devices").get("devices", [])

    def revoke_device(self, device_id: str):
        return self._request("DELETE", f"/devices/{device_id}")

    # ---------------------------------------------------------------- 条目
    def list_items(self, limit: int = 50, before: Optional[str] = None) -> List[ItemMeta]:
        params: Dict[str, Any] = {"limit": int(limit)}
        if before:
            params["before"] = before
        d = self._request("GET", "/items", params=params)
        out = []
        for it in d.get("items", []):
            out.append(
                ItemMeta(
                    id=it["id"],
                    size=int(it["size"]),
                    created_at=int(it["created_at"]),
                    expires_at=int(it["expires_at"]),
                )
            )
        return out

    def list_items_for_sync(self, limit: int = 200) -> List[ItemMeta]:
        d = self._request("GET", "/items/for-sync", params={"limit": int(limit)})
        if not isinstance(d, dict) or not isinstance(d.get("items"), list):
            raise ApiError("自动同步接口返回的数据格式错误", code="bad_response")
        try:
            return [ItemMeta(it["id"], int(it["size"]), int(it["created_at"]),
                             int(it["expires_at"])) for it in d["items"]]
        except (KeyError, TypeError, ValueError) as exc:
            raise ApiError("自动同步接口返回的数据格式错误", code="bad_response") from exc

    def previews(self, items: List[ItemMeta]) -> Dict[str, Optional[Preview]]:
        """批量拉取「加密预览」——体积很小，不含正文，用于历史列表展示。

        注意：这里只下载 preview 字段（默认上限 64KiB），不下载正文。
        """
        if not items:
            return {}
        ids = ",".join(i.id for i in items[:200])
        d = self._request("GET", "/items/previews", params={"ids": ids})
        out: Dict[str, Optional[Preview]] = {}
        for k, v in (d.get("previews") or {}).items():
            if not v:
                out[k] = None
                continue
            try:
                blob = crypto.unb64u(v)
                plain = crypto.open_sealed(self.state.dek, blob, crypto.preview_aad(self.state.user_id, k))
                out[k] = Preview.from_plaintext(plain)
            except Exception:
                out[k] = None
        return out

    def upload(
        self,
        kind: int,
        body: bytes,
        *,
        name: str = "",
        mime: str = "",
        ttl: Optional[int] = None,
        preview: Optional[Preview] = None,
        item_id: Optional[str] = None,
    ) -> ItemMeta:
        st = self._require()
        item_id = item_id or crypto.new_uuid()
        plain = framing.pack_payload(kind, name, mime, body)
        blob = crypto.seal(st.dek, plain, crypto.item_aad(st.user_id, item_id))

        pblob = b""
        if preview is not None:
            pblob = crypto.seal(st.dek, preview.to_plaintext(), crypto.preview_aad(st.user_id, item_id))

        meta = {
            "id": item_id,
            "kind": int(kind),
            "size": len(blob),
            "created_at": int(time.time()),
        }
        if ttl is not None:
            meta["ttl"] = int(ttl)

        files: Dict[str, Any] = {"meta": (None, json.dumps(meta, ensure_ascii=False), "application/json")}
        files["blob"] = ("blob", blob, "application/octet-stream")
        if pblob:
            files["preview"] = ("preview", pblob, "application/octet-stream")

        d = self._request("POST", "/items", files=files)
        return ItemMeta(
            id=d["id"],
            size=int(d.get("size", len(blob))),
            created_at=int(d["created_at"]),
            expires_at=int(d["expires_at"]),
        )

    def upload_text(self, text: str, ttl: Optional[int] = None) -> ItemMeta:
        body = text.encode("utf-8")
        prev = framing.build_preview(KIND_TEXT, "", "text/plain; charset=utf-8", body)
        return self.upload(KIND_TEXT, body, mime="text/plain; charset=utf-8", ttl=ttl, preview=prev)

    def upload_image(self, data: bytes, name: str = "clipboard.png", mime: str = "image/png",
                     thumb: Optional[bytes] = None, width: int = 0, height: int = 0,
                     ttl: Optional[int] = None) -> ItemMeta:
        prev = framing.build_preview(KIND_IMAGE, name, mime, data, thumb, width, height)
        return self.upload(KIND_IMAGE, data, name=name, mime=mime, ttl=ttl, preview=prev)

    def upload_file(self, data: bytes, name: str, mime: str = "application/octet-stream",
                    ttl: Optional[int] = None) -> ItemMeta:
        prev = framing.build_preview(KIND_FILE, name, mime, data)
        return self.upload(KIND_FILE, data, name=name, mime=mime, ttl=ttl, preview=prev)

    def download(self, item_id: str) -> Payload:
        st = self._require()
        resp = self._request("GET", f"/items/{item_id}", raw=True)
        blob = resp.content
        plain = crypto.open_sealed(st.dek, blob, crypto.item_aad(st.user_id, item_id))
        return framing.unpack_payload(plain)

    def item_meta(self, item_id: str) -> ItemMeta:
        d = self._request("GET", f"/items/{item_id}/meta")
        return ItemMeta(d["id"], int(d["size"]), int(d["created_at"]), int(d["expires_at"]))

    def extend(self, item_id: str, seconds: int) -> ItemMeta:
        d = self._request("PATCH", f"/items/{item_id}", json_body={"extend_seconds": int(seconds)})
        return ItemMeta(d["id"], int(d["size"]), int(d["created_at"]), int(d["expires_at"]))

    def set_expires(self, item_id: str, expires_at: int) -> ItemMeta:
        d = self._request("PATCH", f"/items/{item_id}", json_body={"expires_at": int(expires_at)})
        return ItemMeta(d["id"], int(d["size"]), int(d["created_at"]), int(d["expires_at"]))

    def delete(self, item_id: str):
        return self._request("DELETE", f"/items/{item_id}")

    def clear_all(self):
        return self._request("DELETE", "/items")

    # ---------------------------------------------------------------- 工具
    def _require(self) -> SessionState:
        if not self.state:
            raise ApiError("尚未登录", code="not_logged_in")
        return self.state

    def snapshot(self) -> Optional[SessionState]:
        return self.state
