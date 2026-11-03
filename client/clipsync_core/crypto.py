"""ClipSync 端到端加密核心。

密钥体系（全部在客户端/WEB 端完成，服务端永远拿不到任何一把钥匙）:

    MK        = PBKDF2-HMAC-SHA256(password, kdf_salt, kdf_iterations, 32)
    auth_key  = HKDF-SHA256(MK, info=b"clipsync.v1.auth")     -> 发给服务端做身份校验
    master    = HKDF-SHA256(MK, info=b"clipsync.v1.master")   -> 只用于包裹 DEK
    DEK       = 随机 32 字节                                  -> 真正加密剪贴板内容
    wrapped   = AES-256-GCM(master, nonce, DEK, aad=b"CS1DEK")

服务端只保存: kdf_salt / kdf_iterations / wrapped(密文) / scrypt(auth_key)。
密码与 MK、master、DEK 均不出客户端。
"""

from __future__ import annotations

import base64
import os
import secrets
from typing import Tuple

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

KDF_ALGO = "pbkdf2-sha256"
DEFAULT_ITERATIONS = 600_000
MIN_ITERATIONS = 100_000

NONCE_LEN = 12
KEY_LEN = 32
TAG_LEN = 16

INFO_AUTH = b"clipsync.v1.auth"
INFO_MASTER = b"clipsync.v1.master"
AAD_DEK = b"CS1DEK\x01"


# --------------------------------------------------------------------------
# 编码工具（统一使用 base64url 无填充，便于放进 URL / JSON）
# --------------------------------------------------------------------------
def b64u(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def unb64u(text: str) -> bytes:
    if isinstance(text, str):
        text = text.encode("ascii")
    text = text.rstrip(b"=")
    return base64.urlsafe_b64decode(text + b"=" * (-len(text) % 4))


def rand(n: int) -> bytes:
    return secrets.token_bytes(n)


def new_uuid() -> str:
    return secrets.token_hex(16)


# --------------------------------------------------------------------------
# 密钥派生
# --------------------------------------------------------------------------
def derive_keys(password: str, salt: bytes, iterations: int) -> Tuple[bytes, bytes]:
    """返回 (auth_key, master_key)。"""
    if isinstance(password, str):
        password = password.encode("utf-8")
    if iterations < MIN_ITERATIONS:
        raise ValueError(f"KDF 迭代次数过低: {iterations} < {MIN_ITERATIONS}")
    mk = PBKDF2HMAC(
        algorithm=hashes.SHA256(),
        length=KEY_LEN,
        salt=salt,
        iterations=iterations,
    ).derive(password)

    def _hkdf(info: bytes) -> bytes:
        return HKDF(algorithm=hashes.SHA256(), length=KEY_LEN, salt=None, info=info).derive(mk)

    return _hkdf(INFO_AUTH), _hkdf(INFO_MASTER)


def hkdf(key: bytes, info: bytes, length: int = KEY_LEN) -> bytes:
    return HKDF(algorithm=hashes.SHA256(), length=length, salt=None, info=info).derive(key)


# --------------------------------------------------------------------------
# DEK 包裹 / 解包
# --------------------------------------------------------------------------
def generate_dek() -> bytes:
    return rand(KEY_LEN)


def wrap_dek(master: bytes, dek: bytes) -> bytes:
    """返回 nonce(12) || ct+tag。"""
    nonce = rand(NONCE_LEN)
    return nonce + AESGCM(master).encrypt(nonce, dek, AAD_DEK)


def unwrap_dek(master: bytes, wrapped: bytes) -> bytes:
    if len(wrapped) != NONCE_LEN + KEY_LEN + TAG_LEN:
        raise ValueError("wrapped DEK 长度不正确")
    return AESGCM(master).decrypt(wrapped[:NONCE_LEN], wrapped[NONCE_LEN:], AAD_DEK)


# --------------------------------------------------------------------------
# 内容加解密（blob = nonce(12) || ct || tag）
# --------------------------------------------------------------------------
def seal(key: bytes, plaintext: bytes, aad: bytes) -> bytes:
    nonce = rand(NONCE_LEN)
    return nonce + AESGCM(key).encrypt(nonce, plaintext, aad)


def open_sealed(key: bytes, blob: bytes, aad: bytes) -> bytes:
    if len(blob) < NONCE_LEN + TAG_LEN:
        raise ValueError("密文长度不正确")
    return AESGCM(key).decrypt(blob[:NONCE_LEN], blob[NONCE_LEN:], aad)


# --------------------------------------------------------------------------
# AAD 绑定：把密文与「用户 + 条目 ID」绑死，服务端无法把 A 的密文挪给 B
# --------------------------------------------------------------------------
def item_aad(user_id: str, item_id: str) -> bytes:
    return b"CS1AAD\x01" + user_id.encode("utf-8") + b"|" + item_id.encode("utf-8")


def preview_aad(user_id: str, item_id: str) -> bytes:
    return b"CS1PREVIEW\x01" + user_id.encode("utf-8") + b"|" + item_id.encode("utf-8")
