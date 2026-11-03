"""本地保管库：用 Windows DPAPI 保护「本地密钥」，再用本地密钥加密会话凭据。

保存内容：
  * 每个服务器的会话 token
  * 该账号的 DEK（已由密码派生密钥包裹，这里再加一层 DPAPI 保护）
  * KDF 参数，使得重启后无需重新输入密码

Windows 下：local_key 由 CryptProtectData（用户态）保护，只有当前 Windows 用户
能解出；换用户登录或拷贝文件到别的机器都无法解密。
非 Windows（开发/测试）：退化为普通文件 + 0600 权限，并在日志中给出警告。
"""

from __future__ import annotations

import json
import os
import stat
import sys
import tempfile
from typing import Any, Dict

from . import crypto

_IS_WIN = sys.platform.startswith("win")


# --------------------------------------------------------------------------- DPAPI
def dpapi_protect(data: bytes, entropy: bytes = b"ClipSync/v1") -> bytes:
    if not _IS_WIN:
        return data  # 退化：不做保护
    import ctypes
    import ctypes.wintypes as wt

    class DATA_BLOB(ctypes.Structure):
        _fields_ = [("cbData", wt.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    def _mk(b: bytes) -> DATA_BLOB:
        buf = ctypes.create_string_buffer(b, len(b))
        return DATA_BLOB(len(b), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))

    inp = _mk(data)
    ent = _mk(entropy)
    out = DATA_BLOB()
    ok = ctypes.windll.crypt32.CryptProtectData(
        ctypes.byref(inp), None, ctypes.byref(ent), None, None, 0x01, ctypes.byref(out)  # CRYPTPROTECT_UI_FORBIDDEN
    )
    if not ok:
        raise OSError("CryptProtectData 失败")
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(out.pbData)


def dpapi_unprotect(data: bytes, entropy: bytes = b"ClipSync/v1") -> bytes:
    if not _IS_WIN:
        return data
    import ctypes
    import ctypes.wintypes as wt

    class DATA_BLOB(ctypes.Structure):
        _fields_ = [("cbData", wt.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    def _mk(b: bytes) -> DATA_BLOB:
        buf = ctypes.create_string_buffer(b, len(b))
        return DATA_BLOB(len(b), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))

    inp = _mk(data)
    ent = _mk(entropy)
    out = DATA_BLOB()
    ok = ctypes.windll.crypt32.CryptUnprotectData(
        ctypes.byref(inp), None, ctypes.byref(ent), None, None, 0x01, ctypes.byref(out)
    )
    if not ok:
        raise OSError("CryptUnprotectData 失败（换了 Windows 用户？）")
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(out.pbData)


# --------------------------------------------------------------------------- Vault
class Vault:
    VERSION = 1

    def __init__(self, path: str):
        self.path = path
        self.key_path = path + ".key"
        self._key: bytes | None = None

    # 本地密钥 ---------------------------------------------------------
    def _check_key_creation(self):
        if not os.path.lexists(self.path):
            return
        try:
            with open(self.path, "rb") as f:
                data = json.loads(f.read().decode("utf-8"))
            if (not isinstance(data, dict) or data.get("encrypted", False) is not False
                    or "blob" in data or data.get("version", self.VERSION) != self.VERSION):
                raise ValueError("不是明文保管库")
            self._validate_data(data)
        except Exception as exc:
            raise ValueError(f"保管库密钥丢失或原文件无效，原文件未修改：{self.key_path}") from exc

    def _load_key(self) -> bytes:
        if self._key:
            return self._key
        try:
            with open(self.key_path, "rb") as f:
                protected = f.read()
        except FileNotFoundError:
            if os.path.lexists(self.key_path):
                raise ValueError(f"保管库密钥无效，原文件未修改：{self.key_path}")
            self._check_key_creation()
            key = crypto.generate_dek()
            protected = dpapi_protect(key)
            if dpapi_unprotect(protected) != key:
                raise ValueError("保管库密钥保护结果无效")
            os.makedirs(os.path.dirname(self.key_path) or ".", exist_ok=True)
            fd, tmp = tempfile.mkstemp(prefix=".vault-key-", dir=os.path.dirname(self.key_path) or ".")
            try:
                with os.fdopen(fd, "wb") as f:
                    f.write(protected)
                    f.flush()
                    os.fsync(f.fileno())
                self._check_key_creation()
                try:
                    if os.name == "nt":
                        os.rename(tmp, self.key_path)
                        tmp = None
                    else:
                        os.link(tmp, self.key_path)
                except FileExistsError:
                    with open(self.key_path, "rb") as f:
                        protected = f.read()
            finally:
                if tmp is not None:
                    os.remove(tmp)
        key = dpapi_unprotect(protected)
        if len(key) != 32:
            raise ValueError(f"保管库密钥无效，原文件未修改：{self.key_path}")
        self._key = key
        return key

    # 读写 -------------------------------------------------------------
    @staticmethod
    def _empty() -> Dict[str, Any]:
        # profiles 必须是 dict（{profile_key: 会话}）；早期版本误写成 list，
        # 这里统一成 dict，避免调用方 setdefault/[] 赋值时崩掉。
        return {"version": Vault.VERSION, "profiles": {}}

    def load(self) -> Dict[str, Any]:
        if not os.path.exists(self.path):
            return self._empty()
        try:
            with open(self.path, "rb") as f:
                raw = f.read()
            data = json.loads(raw.decode("utf-8"))
            if data.get("encrypted"):
                blob = crypto.unb64u(data["blob"])
                key = self._load_key()
                plain = crypto.open_sealed(key, blob, b"CS1VAULT\x01")
                data = json.loads(plain.decode("utf-8"))
        except Exception as exc:
            raise ValueError(f"无法读取保管库，原文件未修改：{self.path}：{exc}") from exc
        return self._validate_data(data)

    def _validate_data(self, data: Any) -> Dict[str, Any]:
        if not isinstance(data, dict):
            raise ValueError(f"保管库格式无效，原文件未修改：{self.path}")
        profiles = data.get("profiles")
        if isinstance(profiles, list):
            converted = {}
            for entry in profiles:
                if not isinstance(entry, dict):
                    raise ValueError(f"保管库条目格式无效，原文件未修改：{self.path}")
                key = entry.get("key")
                if not key:
                    url, username = entry.get("base_url"), entry.get("username")
                    if not isinstance(url, str) or not url.strip() or not isinstance(username, str) or not username.strip():
                        raise ValueError(f"保管库条目身份不完整，原文件未修改：{self.path}")
                    key = f"{url}|{username}"
                if not isinstance(key, str) or not key.strip() or key == "|" or key in converted:
                    raise ValueError(f"保管库条目标识无效或重复，原文件未修改：{self.path}")
                converted[key] = entry
            profiles = data["profiles"] = converted
        if not isinstance(profiles, dict) or any(not isinstance(key, str) or not key.strip() or key == "|" or not isinstance(value, dict) for key, value in profiles.items()):
            raise ValueError(f"保管库条目格式无效，原文件未修改：{self.path}")
        return data

    def save(self, data: Dict[str, Any]):
        os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
        payload = json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8")
        if _IS_WIN:
            # DPAPI 有长度限制，整体保护不现实；改为保护本地密钥 + AES 加密
            key = self._load_key()
            blob = crypto.seal(key, payload, b"CS1VAULT\x01")
            out = {"version": self.VERSION, "encrypted": True, "blob": crypto.b64u(blob)}
        else:
            out = json.loads(payload.decode("utf-8"))
        import tempfile

        fd, tmp = tempfile.mkstemp(prefix=".vault-", dir=os.path.dirname(self.path) or ".")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(out, f, ensure_ascii=False, indent=2)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self.path)
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)
        try:
            os.chmod(self.path, stat.S_IRUSR | stat.S_IWUSR)
        except Exception:
            pass

    def wipe(self):
        for p in (self.path, self.key_path):
            try:
                os.remove(p)
            except FileNotFoundError:
                pass
