"""Windows 剪贴板读写与缩略图生成（基于 Qt，无需额外依赖）。"""

from __future__ import annotations

import hashlib
import mimetypes
import os
from dataclasses import dataclass
from typing import Optional

from PyQt6.QtCore import QBuffer, QByteArray, QIODevice, QMimeData, QUrl
from PyQt6.QtGui import QImage
from PyQt6.QtWidgets import QApplication

from clipsync_core.framing import KIND_FILE, KIND_IMAGE, KIND_TEXT
from clipsync_win import paths


@dataclass
class Captured:
    kind: int
    data: bytes
    name: str = ""
    mime: str = ""
    width: int = 0
    height: int = 0

    def signature(self) -> str:
        h = hashlib.sha256()
        h.update(bytes([self.kind]))
        h.update(self.name.encode("utf-8"))
        h.update(self.data)
        return h.hexdigest()


def _png_bytes(img: QImage) -> bytes:
    ba = QByteArray()
    buf = QBuffer(ba)
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    img.save(buf, "PNG")
    buf.close()
    return bytes(ba.data())


def capture_file(path: str, max_file_bytes: Optional[int] = None) -> Optional[Captured]:
    if max_file_bytes is not None and os.path.getsize(path) > max_file_bytes:
        return None
    with open(path, "rb") as f:
        data = f.read()
    mime = mimetypes.guess_type(path)[0] or "application/octet-stream"
    img = QImage.fromData(data) if mime.startswith("image/") else QImage()
    if not img.isNull():
        return Captured(KIND_IMAGE, data, os.path.basename(path), mime, img.width(), img.height())
    return Captured(KIND_FILE, data, os.path.basename(path), mime)


def capture(max_file_bytes: Optional[int] = 8 * 1024 * 1024) -> Optional[Captured]:
    """读取当前剪贴板内容。优先级：图片 > 文件 > 文本。"""
    cb = QApplication.clipboard()
    md = cb.mimeData()
    if md is None:
        return None

    if md.hasImage():
        img = cb.image()
        if not img.isNull():
            return Captured(KIND_IMAGE, _png_bytes(img), "clipboard.png", "image/png",
                            img.width(), img.height())

    if md.hasUrls():
        local = [u.toLocalFile() for u in md.urls() if u.isLocalFile()]
        local = [p for p in local if os.path.isfile(p)]
        if local:
            captured = capture_file(local[0], max_file_bytes)
            if captured is not None:
                return captured

    if md.hasText():
        text = md.text()
        if text:
            return Captured(KIND_TEXT, text.encode("utf-8"), "", "text/plain; charset=utf-8")

    if md.hasHtml() and not md.hasText():
        html = md.html()
        if html:
            return Captured(KIND_TEXT, html.encode("utf-8"), "", "text/html; charset=utf-8")
    return None


def make_thumbnail(data: bytes, max_side: int = 320, quality: int = 70) -> Optional[bytes]:
    img = QImage()
    if not img.loadFromData(data):
        return None
    if img.isNull():
        return None
    w, h = img.width(), img.height()
    scale = min(1.0, max_side / max(w, h))
    if scale < 1.0:
        img = img.scaled(int(w * scale), int(h * scale))
    ba = QByteArray()
    buf = QBuffer(ba)
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    img.save(buf, "JPG", quality)
    buf.close()
    return bytes(ba.data())


def set_clipboard(kind: int, data: bytes, name: str = "", mime: str = ""):
    """把取回的内容写回本地剪贴板。"""
    cb = QApplication.clipboard()
    if kind == KIND_TEXT:
        cb.setText(data.decode("utf-8", errors="replace"))
        return True
    if kind == KIND_IMAGE:
        img = QImage()
        if img.loadFromData(data) and not img.isNull():
            cb.setImage(img)
            return True
        return False
    # 文件：落到应用临时目录后把文件引用放进剪贴板
    # 文件名可能自带扩展名（「季度报告.pdf」），不能再拼一次 .pdf
    import ntpath
    import re
    import tempfile

    base = ntpath.basename((name or "").replace("/", "\\"))
    base = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", base).rstrip(". ")
    if base in ("", ".", "..") or re.match(r"^(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\.|$)", base, re.I):
        base = "download.bin"
    if not os.path.splitext(base)[1]:
        base += ".bin"
    directory = tempfile.mkdtemp(prefix="download-", dir=paths.temp_dir())
    path = os.path.join(directory, base)
    try:
        with open(path, "xb") as f:
            f.write(data)
    except Exception:
        try:
            os.remove(path)
        except FileNotFoundError:
            pass
        os.rmdir(directory)
        raise
    md = QMimeData()
    md.setUrls([QUrl.fromLocalFile(path)])
    cb.setMimeData(md)
    return True
