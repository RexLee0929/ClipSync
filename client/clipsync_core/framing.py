"""ClipSync 明文载荷帧格式与预览结构。

加密前的明文布局（小端统一用大端 u16 / u32，方便 JS DataView 对齐）:

    magic     4B  b"CS1P"
    version   1B  0x01
    kind      1B  1=文本 2=图片 3=文件
    name_len  2B  (大端) 文件名 / 文本无
    name      name_len 字节 UTF-8
    mime_len  2B
    mime      mime_len 字节 ASCII
    body      剩余字节
"""

from __future__ import annotations

import json
import mimetypes
import struct
from dataclasses import dataclass
from typing import Optional

MAGIC = b"CS1P"
VERSION = 1

KIND_TEXT = 1
KIND_IMAGE = 2
KIND_FILE = 3
# 仅用于客户端展示，不能写入服务端协议。
KIND_VIDEO = 4


def display_kind(kind: int, name: str = "", mime: str = "") -> int:
    if kind != KIND_FILE:
        return kind
    media_type = (mime or "").split(";", 1)[0].strip().lower()
    if not media_type or media_type == "application/octet-stream":
        media_type = (mimetypes.guess_type(name or "")[0] or "").lower()
    if media_type.startswith("image/"):
        return KIND_IMAGE
    if media_type.startswith("video/"):
        return KIND_VIDEO
    return KIND_FILE


KIND_NAME = {KIND_TEXT: "text", KIND_IMAGE: "image", KIND_FILE: "file"}
NAME_TO_KIND = {v: k for k, v in KIND_NAME.items()}

# 预览默认上限（加密前），服务端还会再校验一次加密后的大小
PREVIEW_SNIPPET_CHARS = 240
PREVIEW_THUMB_MAX_BYTES = 48 * 1024


@dataclass
class Payload:
    kind: int
    name: str
    mime: str
    body: bytes

    @property
    def kind_name(self) -> str:
        return KIND_NAME.get(self.kind, "file")

    @property
    def is_text(self) -> bool:
        return self.kind == KIND_TEXT

    def text(self, encoding: str = "utf-8") -> str:
        return self.body.decode(encoding, errors="replace")


def pack_payload(kind: int, name: str, mime: str, body: bytes) -> bytes:
    nb = (name or "").encode("utf-8")
    mb = (mime or "application/octet-stream").encode("ascii", errors="replace")
    if len(nb) > 0xFFFF or len(mb) > 0xFFFF:
        raise ValueError("name / mime 过长")
    return (
        MAGIC
        + bytes([VERSION, kind])
        + struct.pack(">H", len(nb))
        + nb
        + struct.pack(">H", len(mb))
        + mb
        + body
    )


def unpack_payload(buf: bytes) -> Payload:
    if len(buf) < 8 or buf[:4] != MAGIC:
        raise ValueError("不是合法的 ClipSync 载荷")
    version = buf[4]
    if version != VERSION:
        raise ValueError(f"不支持的载荷版本: {version}")
    kind = buf[5]
    (name_len,) = struct.unpack(">H", buf[6:8])
    off = 8
    name = buf[off : off + name_len].decode("utf-8", errors="replace")
    off += name_len
    if off + 2 > len(buf):
        raise ValueError("载荷截断")
    (mime_len,) = struct.unpack(">H", buf[off : off + 2])
    off += 2
    mime = buf[off : off + mime_len].decode("ascii", errors="replace")
    off += mime_len
    return Payload(kind=kind, name=name, mime=mime, body=buf[off:])


@dataclass
class Preview:
    """列表页用的轻量预览（同样端到端加密后才上传，服务端看不到）。"""

    kind: int
    name: str = ""
    mime: str = ""
    snippet: str = ""
    thumb_b64: Optional[str] = None  # JPEG 缩略图（base64 标准编码）
    width: int = 0
    height: int = 0

    def to_plaintext(self) -> bytes:
        d = {
            "v": 1,
            "k": self.kind,
            "n": self.name,
            "m": self.mime,
            "s": self.snippet,
            "t": self.thumb_b64,
            "w": self.width,
            "h": self.height,
        }
        return json.dumps(d, ensure_ascii=False, separators=(",", ":")).encode("utf-8")

    @staticmethod
    def from_plaintext(buf: bytes) -> "Preview":
        d = json.loads(buf.decode("utf-8"))
        return Preview(
            kind=int(d.get("k", KIND_FILE)),
            name=d.get("n", "") or "",
            mime=d.get("m", "") or "",
            snippet=d.get("s", "") or "",
            thumb_b64=d.get("t"),
            width=int(d.get("w", 0)),
            height=int(d.get("h", 0)),
        )


def build_preview(kind: int, name: str, mime: str, body: bytes, thumb_bytes: bytes | None = None,
                  width: int = 0, height: int = 0) -> Preview:
    snippet = ""
    if kind == KIND_TEXT:
        try:
            snippet = body.decode("utf-8", errors="replace")
        except Exception:
            snippet = ""
        snippet = snippet.replace("\r\n", "\n").replace("\r", "\n")
        if len(snippet) > PREVIEW_SNIPPET_CHARS:
            snippet = snippet[:PREVIEW_SNIPPET_CHARS] + "…"
    elif kind == KIND_FILE:
        snippet = name
    return Preview(
        kind=kind,
        name=name,
        mime=mime,
        snippet=snippet,
        thumb_b64=_b64std(thumb_bytes) if thumb_bytes else None,
        width=width,
        height=height,
    )


def _b64std(b: bytes) -> str:
    import base64

    return base64.b64encode(b).decode("ascii")
